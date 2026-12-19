import com.sun.jdi.*;
import com.sun.jdi.event.*;
import java.io.*;
import java.net.*;
import java.util.UUID;
import java.util.stream.Collectors;

/** Exercise the frozen store fixtures. The service initiates both connections on loopback.
 * JDI observes actual return values and source positions without changing the Git sources. */
public final class JavaGraphRpc {
    static final String HOST = "127.0.0.1";
    static final String[] CASES = {"refund", "stock", "coupon", "expiry", "late"};

    private static void serve(int port) throws Exception {
        var time = new RefundRule();
        var stock = new StockRule();
        var coupon = new CouponRule();
        try (var wire = new Socket(HOST, port)) {
            wire.setSoTimeout(10000);
            var input = new DataInputStream(wire.getInputStream());
            var output = new DataOutputStream(wire.getOutputStream());
            for (String kind : CASES) {
                String trace = input.readUTF();
                if (!kind.equals(input.readUTF())) throw new IOException("wrong operation");
                int result = Orders.receive(kind, time, stock, coupon, 5, 3, input.readLong(), 101, 100);
                output.writeUTF(trace);
                output.writeInt(result);
            }
        }
    }

    private static String site(Location where) throws Exception {
        return where.sourceName() + ":" + where.declaringType().name() + "." +
               where.method().name() + ":" + where.lineNumber();
    }

    private static int exchange(VirtualMachine vm, Socket socket, String kind) throws Exception {
        var entry = StackWalker.getInstance().walk(s -> s.filter(f -> f.getClassName().equals("Store"))
                .findFirst().orElseThrow());
        String trace = UUID.randomUUID().toString().replace("-", "");
        long accepted = kind.equals("expiry") ? 100 : kind.equals("late") ? 101 : 99;
        var output = new DataOutputStream(socket.getOutputStream());
        output.writeUTF(trace);
        output.writeUTF(kind);
        output.writeLong(accepted);
        EventSet events = vm.eventQueue().remove(10000);
        if (events == null) throw new IOException("missing service return");
        int measured;
        String positions;
        try {
            if (events.size() != 1 || !(events.iterator().next() instanceof MethodExitEvent exit))
                throw new IOException("unexpected JDI event");
            String args = exit.thread().frame(0).getArgumentValues().stream()
                    .map(arg -> Long.toString(((PrimitiveValue)arg).longValue()))
                    .collect(Collectors.joining(",", "[", "]"));
            positions = args + " " + entry.getFileName() + ":" + entry.getClassName() + "." + entry.getMethodName() +
                        ":" + entry.getLineNumber() + " " + site(exit.thread().frame(1).location()) +
                        " " + site(exit.location());
            measured = ((PrimitiveValue)exit.returnValue()).intValue();
        } finally {
            events.resume();
        }
        var input = new DataInputStream(socket.getInputStream());
        if (!trace.equals(input.readUTF()) || measured != input.readInt()) throw new IOException("RPC mismatch");
        System.out.println(kind + " " + trace + " " + measured + " " + positions);
        return measured;
    }

    public static void main(String[] args) throws Exception {
        boolean nextVersion = args.length == 1 && args[0].equals("v5");
        if (!nextVersion && args.length == 1) {
            serve(Integer.parseInt(args[0]));
            return;
        }
        var listener = Bootstrap.virtualMachineManager().listeningConnectors().stream()
                .filter(c -> c.name().equals("com.sun.jdi.SocketListen")).findFirst().orElseThrow();
        var config = listener.defaultArguments();
        config.get("localAddress").setValue(HOST);
        config.get("timeout").setValue("10000");
        try (var server = new ServerSocket(0, 1, InetAddress.getByName(HOST))) {
            server.setSoTimeout(10000);
            String address = listener.startListening(config);
            System.out.println(HOST + address.substring(address.lastIndexOf(':')) + " " + server.getLocalPort());
            VirtualMachine vm;
            try {
                vm = listener.accept(config);
            } finally {
                listener.stopListening(config);
            }
            EventSet startup = vm.eventQueue().remove(10000);
            if (startup == null || !(startup.iterator().next() instanceof VMStartEvent))
                throw new IOException("missing service JVM");
            startup.resume();
            try (var wire = server.accept()) {
                wire.setSoTimeout(10000);
                var exit = vm.eventRequestManager().createMethodExitRequest();
                exit.addClassFilter("*Rule");
                exit.enable();
                int[] results = new int[CASES.length];
                for (int i = 0; i < CASES.length; i++) {
                    String kind = CASES[i];
                    results[i] = Store.send(() -> exchange(vm, wire, kind));
                }
                System.out.println("AC-01 " + (Orders.remaining(5, 3) == 2));
                System.out.println("AC-02 " + (results[1] == 3));
                System.out.println("AC-03 " + (results[2] == 1 && results[3] == 0 && results[4] == 0));
                int limit = nextVersion ? 5 : 7;
                System.out.println("AC-04 " + (Store.refundable(limit, results[0]) &&
                        !Store.refundable(limit + 1, results[0]) && !Store.refundable(-1, results[0])));
            }
        }
    }
}
