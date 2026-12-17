import com.sun.jdi.*;
import com.sun.jdi.event.*;
import java.io.*;
import java.net.*;
import java.util.UUID;

/** Single request on IPv4 loopback. The client observes the unmodified service's method exit via JDI. */
public final class RpcExample {
    private static final String HOST = "127.0.0.1";

    public static void main(String[] args) throws Exception {
        if (args.length == 1) {
            Policy policy = new LiveRule();
            try (var wire = new Socket(HOST, Integer.parseInt(args[0]))) {
                wire.setSoTimeout(10000);
                String trace = new DataInputStream(wire.getInputStream()).readUTF();
                int result = Orders.receive(policy);
                var reply = new DataOutputStream(wire.getOutputStream());
                reply.writeUTF(trace);
                reply.writeInt(result);
            }
            return;
        }

        // Both connections originate in the child. The service never opens a debugger port.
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
            if (startup == null || !(startup.iterator().next() instanceof VMStartEvent)) {
                throw new IOException("missing JVM startup event");
            }
            startup.resume();
            try (var wire = server.accept()) {
                wire.setSoTimeout(10000);
                var exit = vm.eventRequestManager().createMethodExitRequest();
                exit.addClassFilter("*Rule");
                exit.enable();
                int measured = Store.send(() -> exchange(wire, vm));
                var reply = new DataInputStream(wire.getInputStream());
                String ack = reply.readUTF();
                if (!trace.equals(ack) || measured != reply.readInt()) throw new AssertionError("RPC mismatch");
                System.out.println(ack + " " + measured);
            }
        }
    }

    private static final String trace = UUID.randomUUID().toString().replace("-", "");

    private static int exchange(Socket wire, VirtualMachine vm) throws Exception {
        var entry = StackWalker.getInstance().walk(s -> s.filter(f -> f.getClassName().equals("Store"))
                .findFirst().orElseThrow());
        System.out.println(entry.getFileName() + " " + entry.getClassName() + "." + entry.getMethodName()
                           + " " + entry.getLineNumber());
        new DataOutputStream(wire.getOutputStream()).writeUTF(trace);
        for (;;) {
            EventSet events = vm.eventQueue().remove(10000);
            if (events == null) throw new IOException("method exit timeout");
            try {
                for (var event : events) {
                    if (event instanceof MethodExitEvent done) {
                        print(done.thread().frame(1).location());
                        print(done.location());
                        return ((IntegerValue)done.returnValue()).value();
                    }
                }
            } finally {
                events.resume();
            }
        }
    }

    private static void print(Location loc) throws Exception {
        System.out.println(loc.sourceName() + " " + loc.declaringType().name() + "." + loc.method().name()
                           + " " + loc.lineNumber());
    }
}
