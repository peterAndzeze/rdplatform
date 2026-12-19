import java.io.*;
import java.net.*;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.*;
import java.util.concurrent.atomic.AtomicInteger;

// A short-lived, local Java process per service. One ledger per service instance.
// Business responses come from the authorized Git blobs, never the case oracle.
public final class NetworkRpc {
    interface Business { Receipt apply(String role, String payload); }
    record Receipt(String request, String response, int units, int amount) {}
    private final ConcurrentMap<String, Receipt> ledger = new ConcurrentHashMap<>();
    private final AtomicInteger executions = new AtomicInteger();
    private final AtomicInteger received = new AtomicInteger();
    private final AtomicInteger losses = new AtomicInteger();
    private final AtomicInteger conflicts = new AtomicInteger();
    private final String role;
    private final Business business;
    private final String secret = System.getenv("RPC_SESSION");

    private NetworkRpc(String role, Business business) {
        this.business = business;
        this.role = role;
    }

    private void handle(Socket socket) {
        try (socket) {
            socket.setSoTimeout(10000);
            var reader = new BufferedReader(new InputStreamReader(socket.getInputStream(), StandardCharsets.US_ASCII));
            var writer = new PrintWriter(socket.getOutputStream(), true, StandardCharsets.US_ASCII);
            String[] args = reader.readLine().split(" ");
            if (!secret.equals(args[0])) return;
            if (args[1].equals("stats")) {
                int units = ledger.values().stream().mapToInt(Receipt::units).sum();
                int amount = ledger.values().stream().mapToInt(Receipt::amount).sum();
                writer.printf("%d,%d,%d,%d,%d,%d,%d%n", ledger.size(), executions.get(),
                        received.get(), losses.get(), conflicts.get(), units, amount);
                return;
            }
            if (!args[1].matches("[0-9a-f]{32}")) return;
            received.incrementAndGet();
            Receipt entry = ledger.computeIfAbsent(args[1], key -> {
                Receipt result = business.apply(role, args[2]);
                executions.incrementAndGet();
                return result;
            });
            if (!entry.request().equals(args[2])) {
                conflicts.incrementAndGet();
                writer.println("conflict");
            } else if (args[3].equals("drop")) {
                // Commit the effect, then close without acknowledging the first request.
                losses.incrementAndGet();
            } else {
                writer.println(entry.response());
            }
        } catch (Exception error) {
            error.printStackTrace();
        }
    }

    static void serve(String role, Business business) throws IOException {
        var service = new NetworkRpc(role, business);
        var workers = Executors.newFixedThreadPool(12);
        try (var listener = new ServerSocket(0, 128, InetAddress.getByName("127.0.0.1"))) {
            System.out.println(listener.getLocalPort());
            while (true) {
                Socket connection = listener.accept();
                workers.execute(() -> service.handle(connection));
            }
        } finally {
            workers.shutdownNow();
        }
    }
}
