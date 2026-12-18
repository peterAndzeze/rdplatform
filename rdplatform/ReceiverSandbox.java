import com.google.gson.JsonParser;
import okhttp3.mockwebserver.*;
import java.io.*;
import java.net.InetAddress;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.SQLException;
import java.util.*;
import java.util.concurrent.TimeUnit;

// Separate process. Control and ledger queries are available only on the parent's pipe.
public final class ReceiverSandbox {
    static final class Entry {
        String fault = "";
        long attempts;
        String first;
        Connection observer;

        void arm(String[] command) throws SQLException {
            fault = command[3];
            if (command.length == 4) return;
            // Connect before issuing the business request. Only the parent pipe can supply
            // a temporary observer; neither the URL nor credentials come from the HTTP client.
            observer = DriverManager.getConnection(
                    "jdbc:mysql://127.0.0.1:" + Integer.parseInt(command[4]) + "/" + command[5]
                    + "?useSSL=false&allowPublicKeyRetrieval=true&allowLoadLocalInfile=false"
                    + "&connectTimeout=2000&socketTimeout=2000", command[6], command[7]);
            // Keep dispatch-time observation bounded below the client's 500 ms retry.
            observer.setNetworkTimeout(Runnable::run, 200);
            // Warm the driver and response classes before HTTP starts. No business table,
            // key, or side effect participates. Never reuse this result as evidence.
            try (var query = observer.prepareStatement(
                    "SELECT COUNT(*), COALESCE(SUM(amount),0), " +
                    "(SELECT COALESCE(SUM(1-acknowledged),0) FROM " +
                    "(SELECT 0 acknowledged, '' operation_id) o WHERE operation_id=?) " +
                    "FROM (SELECT 0 amount, '' operation_id) l WHERE operation_id=?")) {
                query.setString(1, "warmup");
                query.setString(2, "warmup");
                try (var rows = query.executeQuery()) {
                    if (!rows.next() || rows.getLong(1) != 0 || rows.getLong(2) != 0 || rows.getLong(3) != 0)
                        throw new SQLException("observer unavailable");
                }
            }
            JsonParser.parseString("{}").getAsJsonObject();
            new MockResponse().setHeader("Content-Type","application/json").setBody("{}")
                    .setHeadersDelay(2, TimeUnit.SECONDS);
        }

        String observe(String operation) {
            if (observer == null) return null;
            // A single consistent read before the first external effect. No table locks, trigger,
            // polling, or synthetic reply delay. An unavailable witness invalidates only the proof.
            try (var db = observer; var query = db.prepareStatement(
                    "SELECT COUNT(*), COALESCE(SUM(amount),0), " +
                    "(SELECT COALESCE(SUM(1-acknowledged),0) FROM outbox WHERE operation_id=?) " +
                    "FROM ledger WHERE operation_id=?")) {
                query.setString(1, operation);
                query.setString(2, operation);
                try (var rows = query.executeQuery()) {
                    if (rows.next()) return rows.getLong(1) + " " + rows.getLong(2) + " " + rows.getLong(3);
                }
            } catch (SQLException unavailable) {
                // Do not reveal connection or schema details through the control protocol.
            }
            return null;
        }

        final Map<String,Long> committed = new HashMap<>();
    }

    static final class Endpoint extends Dispatcher {
        final Map<String,Entry> audit = new HashMap<>();
        final MockWebServer http = new MockWebServer();

        Endpoint() throws IOException {
            http.setDispatcher(this);
            http.start(InetAddress.getByName("127.0.0.1"), 0);
        }

        synchronized Entry get(String id) {
            return audit.computeIfAbsent(id, k -> new Entry());
        }

        synchronized String read(String id) {
            Entry e = get(id);
            return e.committed.size() + " " + e.committed.values().stream().mapToLong(v -> v).sum() + " " + e.attempts;
        }

        synchronized String first(String id) {
            String sample = get(id).first;
            return sample == null ? "missing" : sample;
        }

        public synchronized MockResponse dispatch(RecordedRequest req) {
            if (!"POST".equals(req.getMethod()) || !"/effects".equals(req.getPath()) || req.getBodySize() > 1024)
                return new MockResponse().setResponseCode(400);
            var payload = JsonParser.parseString(req.getBody().readUtf8()).getAsJsonObject();
            String operation = payload.get("operation_id").getAsString();
            String key = payload.get("key").getAsString();
            long amount = payload.get("amount").getAsLong();
            if (key.isBlank() || amount <= 0) return new MockResponse().setResponseCode(400);
            Entry row = get(operation);
            String fault = ++row.attempts == 1 ? row.fault : "";
            String local = row.attempts == 1 ? row.observe(operation) : null;
            if (!fault.equals("timeout_before")) {
                Long previous = row.committed.putIfAbsent(key, amount);
                if (previous != null && previous.longValue() != amount) return new MockResponse().setResponseCode(409);
            }
            // Capture the first outcome inside dispatch, before any retry can change the ledger.
            if (local != null) row.first = read(operation) + " " + local;
            MockResponse response = new MockResponse().setHeader("Content-Type","application/json").setBody("{\"ok\":true}");
            if (fault.startsWith("timeout_")) response.setHeadersDelay(2, TimeUnit.SECONDS);
            return response;
        }
    }

    public static void main(String[] args) throws Exception {
        Map<Integer,Endpoint> endpoints = new HashMap<>();
        try (var input = new BufferedReader(new InputStreamReader(System.in))) {
            String line;
            while ((line = input.readLine()) != null) {
                String[] parts = line.split(" ");
                if (parts[0].equals("open")) {
                    var endpoint = new Endpoint();
                    int port = endpoint.http.getPort();
                    endpoints.put(port, endpoint);
                    System.out.println(port);
                } else {
                    var endpoint = endpoints.get(Integer.parseInt(parts[1]));
                    if (parts[0].equals("arm")) {
                        try {
                            synchronized (endpoint) { endpoint.get(parts[2]).arm(parts); }
                            System.out.println("ok");
                        } catch (SQLException unavailable) {
                            System.out.println("unavailable");
                        }
                    } else if (parts[0].equals("first")) {
                        System.out.println(endpoint.first(parts[2]));
                    } else System.out.println(endpoint.read(parts[2]));
                }
            }
        } finally {
            for (var endpoint : endpoints.values()) endpoint.http.shutdown();
        }
    }
}
