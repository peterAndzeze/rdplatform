import java.io.*;
import java.net.*;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.concurrent.*;
import java.util.concurrent.atomic.AtomicInteger;

// A short-lived, local Java process per service. One ledger per service instance.
// Business responses come from the authorized Git blobs, never the case oracle.
public final class NetworkRpc {
    private record Receipt(String request, String response, int units, int amount) {}
    private final ConcurrentMap<String, Receipt> ledger = new ConcurrentHashMap<>();
    private final AtomicInteger executions = new AtomicInteger();
    private final AtomicInteger received = new AtomicInteger();
    private final AtomicInteger losses = new AtomicInteger();
    private final AtomicInteger conflicts = new AtomicInteger();
    private final String role;
    private final String secret = System.getenv("RPC_SESSION");

    private NetworkRpc(String role) {
        this.role = role;
    }

    private Receipt apply(String payload) {
        int[] a = Arrays.stream(payload.split(",")).mapToInt(Integer::parseInt).toArray();
        int age = a[0], days = a[1], count = a[2], unit = a[3], total = a[4];
        boolean accepted = a[5] == 1;
        int units = 0, amount = 0;
        String answer;
        switch (role) {
            case "orders" -> {
                if (Orders.cancel() != days) throw new IllegalStateException();
                units = Orders.eligible(age, count, total) ? 1 : 0;
                answer = Integer.toString(units);
            }
            case "stock" -> {
                if (Stock.cancel() != days) throw new IllegalStateException();
                units = Stock.release(age, accepted, count);
                answer = Integer.toString(units);
            }
            case "settlement" -> {
                if (Settlement.cancel() != days) throw new IllegalStateException();
                amount = Settlement.amount(age, accepted, count, unit);
                answer = Integer.toString(amount);
            }
            case "reminders" -> {
                if (Reminders.cancel() != days) throw new IllegalStateException();
                // A notification cannot be emitted before both upstream effects are reconciled.
                if ((accepted && a[6] != count) || (!accepted && a[6] != 0)
                        || a[7] != Math.multiplyExact(a[6], unit)) throw new IllegalStateException();
                units = Reminders.validAt(age, Reminders.refundDays(), count) ? 1 : 0;
                amount = ReminderValue.value(unit, total, count);
                answer = units + "," + amount;
            }
            default -> throw new IllegalArgumentException();
        }
        executions.incrementAndGet();
        return new Receipt(payload, answer, units, amount);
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
            Receipt entry = ledger.computeIfAbsent(args[1], key -> apply(args[2]));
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

    public static void main(String[] args) throws IOException {
        var service = new NetworkRpc(args[0]);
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
