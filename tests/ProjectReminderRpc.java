import java.io.*;
import java.net.*;
import java.util.UUID;

/** Run the store and reminder snapshots in separate JVMs on loopback only. */
public final class ProjectReminderRpc {
    static final String HOST = "127.0.0.1";
    static final String SESSION = System.getenv("RPC_SESSION");

    static void serve(int count, int skew) throws Exception {
        try (var server = new ServerSocket(0, 1, InetAddress.getByName(HOST))) {
            server.setSoTimeout(10000);
            System.out.println(server.getLocalPort());
            try (var socket = server.accept()) {
                socket.setSoTimeout(10000);
                var in = new DataInputStream(socket.getInputStream());
                var out = new DataOutputStream(socket.getOutputStream());
                if (!SESSION.equals(in.readUTF())) throw new IOException("wrong session");
                for (int i = 0; i < count; i++) {
                    String trace = in.readUTF();
                    int age = Math.addExact(in.readInt(), skew);
                    boolean valid = Reminders.validAt(age);
                    out.writeUTF(trace);
                    out.writeInt(age);
                    out.writeBoolean(valid);
                }
            }
        }
    }

    static void request(int port, String[] args) throws Exception {
        try (var socket = new Socket(HOST, port)) {
            socket.setSoTimeout(10000);
            var in = new DataInputStream(socket.getInputStream());
            var out = new DataOutputStream(socket.getOutputStream());
            out.writeUTF(SESSION);
            for (int i = 2; i < args.length; i++) {
                int age = Integer.parseInt(args[i]);
                // Exercise the actual dynamic refund policy, not Store's static fallback.
                int deadline = Orders.receive("refund", new RefundRule(), new StockRule(), new CouponRule(),
                                              5, 3, 99, 101, 100);
                boolean refundable = Store.refundable(age, deadline);
                String trace = UUID.randomUUID().toString().replace("-", "");
                int reminder = Store.send(() -> {
                    out.writeUTF(trace);
                    out.writeInt(age);
                    if (!trace.equals(in.readUTF())) throw new IOException("mismatched trace");
                    int observedAge = in.readInt();
                    int eligible = in.readBoolean() ? 1 : 0;
                    System.out.print(trace + " " + age + " " + observedAge + " ");
                    return eligible;
                });
                System.out.println((refundable ? 1 : 0) + " " + reminder);
            }
        }
    }

    public static void main(String[] args) throws Exception {
        if (SESSION == null || SESSION.isBlank()) throw new IOException("missing session");
        if ("target".equals(args[0])) serve(Integer.parseInt(args[1]), Integer.parseInt(args[2]));
        else if ("source".equals(args[0])) request(Integer.parseInt(args[1]), args);
        else throw new IOException("unknown role");
    }
}
