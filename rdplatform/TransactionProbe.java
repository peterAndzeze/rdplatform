import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import java.io.*;
import java.net.*;
import java.nio.file.Path;
import java.sql.*;
import java.util.*;
import java.util.concurrent.*;
import java.util.concurrent.atomic.AtomicInteger;
import javax.tools.ToolProvider;

// Only the platform's byte-for-byte verified Effect implementations enter this process.
public final class TransactionProbe {
    public interface Handler {
        void apply(Request request) throws Exception;
    }

    private static Handler compile(int slot) throws Exception {
        Path root = Path.of("repo" + slot);
        int status = ToolProvider.getSystemJavaCompiler().run(null, null, null,
            "-proc:none", "--release", "17", "-classpath", "driver", "-d", root.toString(),
            root.resolve("Effect.java").toString());
        if (status != 0) throw new IOException("invalid policy");
        try (var loader = new URLClassLoader(new URL[]{root.toUri().toURL()})) {
            return (Handler) loader.loadClass("Effect").getConstructor().newInstance();
        }
    }

    // The receiving system and caller commit independently, including on a lost response.
    private static Connection open(String store) throws SQLException {
        return DriverManager.getConnection("jdbc:h2:mem:" + store + ";DB_CLOSE_DELAY=-1;LOCK_TIMEOUT=5000");
    }

    private static void initialize(String store) throws SQLException {
        try (var db = open(store); var sql = db.createStatement()) {
            sql.execute("CREATE TABLE ledger (dedup VARCHAR PRIMARY KEY, operation VARCHAR NOT NULL, "
                + "amount BIGINT NOT NULL, acknowledged BOOLEAN NOT NULL)");
        }
    }

    private static boolean insert(Connection db, String key, String operation, long amount) throws SQLException {
        try (var sql = db.prepareStatement("INSERT INTO ledger VALUES (?, ?, ?, false)")) {
            sql.setString(1, key);
            sql.setString(2, operation);
            sql.setLong(3, amount);
            sql.executeUpdate();
            return true;
        } catch (SQLException e) {
            if ("23505".equals(e.getSQLState())) return false;
            throw e;
        }
    }

    private record Totals(int count, long sum, int confirmed) {}

    private static Totals read(String store, String operation) throws SQLException {
        try (var db = open(store); var sql = db.prepareStatement(
                "SELECT COUNT(*), SUM(amount), COUNT(CASE WHEN acknowledged THEN 1 END) "
                + "FROM ledger WHERE operation=?")) {
            sql.setString(1, operation);
            try (var rows = sql.executeQuery()) {
                rows.next();
                return new Totals(rows.getInt(1), rows.getLong(2), rows.getInt(3));
            }
        }
    }

    private static final class Rollback extends Exception {}

    public static final class Transaction implements AutoCloseable {
        private final Request request;
        private final Connection db;
        private String key;

        private Transaction(Request request) throws SQLException {
            this.request = request;
            db = open("orders");
            db.setAutoCommit(false);
        }

        public boolean reserve(String key) throws SQLException {
            this.key = key;
            return insert(db, key, request.businessKey(), request.trial.amount);
        }

        public void commit() throws Exception {
            if (request.trial.fault.equals("rollback") && request.delivery == 1) {
                // At this point the INSERT has succeeded in our still-open transaction.
                db.rollback();
                throw new Rollback();
            }
            db.commit();
        }

        public void confirm() throws SQLException {
            try (var sql = db.prepareStatement("UPDATE ledger SET acknowledged=true WHERE dedup=?")) {
                sql.setString(1, key);
                if (sql.executeUpdate() != 1) throw new SQLException("missing row");
                db.commit();
            }
        }

        public void close() throws SQLException {
            try (db) { db.rollback(); }
        }
    }

    // POST with a fixed-length body avoids transparent retries by the HTTP stack.
    private static int post(URL url, String body, int timeout) throws IOException {
        HttpURLConnection client = (HttpURLConnection) url.openConnection(Proxy.NO_PROXY);
        client.setRequestMethod("POST");
        client.setDoOutput(true);
        client.setInstanceFollowRedirects(false);
        client.setConnectTimeout(3000);
        client.setReadTimeout(timeout);
        client.setRequestProperty("Connection", "close");
        byte[] data = body.getBytes(java.nio.charset.StandardCharsets.US_ASCII);
        client.setFixedLengthStreamingMode(data.length);
        try {
            try (var stream = client.getOutputStream()) { stream.write(data); }
            return client.getResponseCode();
        } finally {
            client.disconnect();
        }
    }

    private static String body(HttpExchange exchange) throws IOException {
        if (!"POST".equals(exchange.getRequestMethod())) throw new IOException("unexpected method");
        return new String(exchange.getRequestBody().readNBytes(256), java.nio.charset.StandardCharsets.US_ASCII);
    }

    public static final class Request {
        private final Trial trial;
        private final int delivery;

        private Request(Trial trial, int delivery) {
            this.trial = trial;
            this.delivery = delivery;
        }
        public Transaction begin() throws SQLException { return new Transaction(this); }
        public String businessKey() { return trial.scope; }
        public String deliveryKey() { return trial.scope + ":" + delivery; }
        public String attemptKey(int attempt) { return deliveryKey() + ":" + attempt; }

        public void post(String key) throws Exception {
            boolean inject = trial.fault.startsWith("timeout") && trial.attempts.get() == 0;
            try {
                if (TransactionProbe.post(trial.external, key + " " + trial.amount, inject ? 150 : 5000) != 204)
                    throw new IOException("invalid receiver response");
            } catch (SocketTimeoutException e) {
                if (!inject || !trial.atFault.await(3, TimeUnit.SECONDS))
                    throw new IOException("timeout did not reach the intended point");
                trial.timedOut = true;
                trial.captureIntermediate();
                trial.release.countDown();
                throw e;
            }
        }
    }

    private static final class Trial {
        final String id, scope;
        final AtomicInteger attempts = new AtomicInteger();
        final AtomicInteger requests = new AtomicInteger();
        final CountDownLatch atFault = new CountDownLatch(1), release = new CountDownLatch(1);
        final CyclicBarrier concurrent = new CyclicBarrier(2);
        final String fault;
        final long amount;
        final URL external, service;
        final Handler handler;
        volatile boolean timedOut, rolledBack;
        volatile int midLocal, midExternal;

        Trial(HttpServer api, HttpServer receiver, Handler handler, int slot, String id,
              String fault, long amount) throws Exception {
            this.id = id;
            this.scope = slot + "/" + id;
            this.fault = fault;
            this.amount = amount;
            this.handler = handler;
            external = endpoint(receiver, this::receive);
            service = endpoint(api, this::apply);
        }

        private URL endpoint(HttpServer server, com.sun.net.httpserver.HttpHandler action) throws Exception {
            String path = "/" + UUID.randomUUID();
            server.createContext(path, action);
            return new URI("http", null, "127.0.0.1", server.getAddress().getPort(), path, null, null).toURL();
        }

        void captureIntermediate() throws SQLException {
            midLocal = read("orders", scope).count;
            midExternal = read("receiver", scope).count;
        }

        void receive(HttpExchange exchange) throws IOException {
            try (exchange) {
                String[] fields = body(exchange).split(" ");
                long value = Long.parseLong(fields[1]);
                int attempt = attempts.incrementAndGet();
                boolean pause = attempt == 1 && fault.startsWith("timeout");
                if (!(pause && fault.equals("timeout_before"))) {
                    try (var db = open("receiver")) {
                        insert(db, fields[0], scope, value);
                    }
                }
                if (pause) {
                    // Hold the response until the actual client's socket read times out.
                    atFault.countDown();
                    if (!release.await(8, TimeUnit.SECONDS)) throw new IOException("no timeout observed");
                }
                exchange.sendResponseHeaders(204, -1);
            } catch (SQLException | InterruptedException e) {
                throw new IOException(e);
            }
        }

        void apply(HttpExchange exchange) throws IOException {
            try (exchange) {
                if (!id.equals(body(exchange))) throw new IOException("wrong operation");
                int status;
                try {
                    int delivery = requests.incrementAndGet();
                    if (fault.equals("duplicate")) concurrent.await(5, TimeUnit.SECONDS);
                    handler.apply(new Request(this, delivery));
                    status = 204;
                } catch (Rollback injected) {
                    rolledBack = true;
                    status = 409;
                } catch (SocketTimeoutException e) {
                    status = 504;
                } catch (Exception e) {
                    throw new IOException(e);
                }
                exchange.sendResponseHeaders(status, -1);
            }
        }

        void run(ExecutorService pool) throws Exception {
            if (fault.equals("duplicate")) {
                Future<Integer> second = pool.submit(() -> post(service, id, 9000));
                if (post(service, id, 9000) != 204 || second.get() != 204)
                    throw new IOException("duplicate call failed");
            } else {
                int status = post(service, id, 9000);
                if (fault.equals("rollback")) {
                    if (status != 409 || !rolledBack) throw new IOException("expected rollback");
                    captureIntermediate();
                    if (post(service, id, 9000) != 204) throw new IOException("failed redelivery");
                } else if (status != 204 && !(status == 504 && timedOut)) {
                    throw new IOException("unexpected status");
                }
            }
        }

        boolean once() throws SQLException {
            return read("orders", scope).equals(new Totals(1, amount, 1))
                && read("receiver", scope).equals(new Totals(1, amount, 0));
        }

        void report(int index, boolean control) throws SQLException {
            var local = read("orders", scope);
            var remote = read("receiver", scope);
            System.out.printf(Locale.ROOT, "%d %s %d %d %d %d %d %d %d %d %d %d %d %d%n",
                index, id, local.count, remote.count, local.sum, remote.sum, attempts.get(), rolledBack ? 1 : 0,
                timedOut ? 1 : 0, control ? 1 : 0, midLocal, midExternal, requests.get(), local.confirmed);
        }
    }

    private static HttpServer listen(ExecutorService pool) throws IOException {
        var server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 16);
        server.setExecutor(pool);
        server.start();
        return server;
    }

    public static void main(String[] args) throws Exception {
        initialize("orders");
        initialize("receiver");
        ExecutorService pool = Executors.newFixedThreadPool(8);
        var receiver = listen(pool);
        var operations = new HashMap<String, String>();
        var services = new HashMap<Integer, HttpServer>();
        var handlers = new HashMap<Integer, Handler>();
        try (var input = new BufferedReader(new InputStreamReader(System.in))) {
            String line;
            int index = 0;
            while ((line = input.readLine()) != null) {
                String[] row = line.split(" ");
                int slot = Integer.parseInt(row[0]);
                if (!handlers.containsKey(slot)) {
                    handlers.put(slot, compile(slot));
                    services.put(slot, listen(pool));
                }
                var api = services.get(slot);
                var handler = handlers.get(slot);
                String id = operations.computeIfAbsent(row[1], fault -> UUID.randomUUID().toString());
                var trial = new Trial(api, receiver, handler, slot, id, row[1], Long.parseLong(row[2]));
                trial.run(pool);
                var control = new Trial(api, receiver, handler, slot, UUID.randomUUID().toString(),
                                        "control", trial.amount + 1);
                control.run(pool);
                trial.report(index++, control.once());
            }
        } finally {
            receiver.stop(0);
            for (var api : services.values()) api.stop(0);
            pool.shutdownNow();
        }
    }
}
