import com.google.gson.JsonParser;
import okhttp3.mockwebserver.*;
import java.io.*;
import java.net.InetAddress;
import java.util.*;
import java.util.concurrent.TimeUnit;

// Separate process. Control and ledger queries are available only on the parent's pipe.
public final class ReceiverSandbox {
    static final class Entry {
        String fault = "";
        long attempts;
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
            if (!fault.equals("timeout_before")) {
                Long previous = row.committed.putIfAbsent(key, amount);
                if (previous != null && previous.longValue() != amount) return new MockResponse().setResponseCode(409);
            }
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
                        synchronized (endpoint) { endpoint.get(parts[2]).fault = parts[3]; }
                        System.out.println("ok");
                    } else System.out.println(endpoint.read(parts[2]));
                }
            }
        } finally {
            for (var endpoint : endpoints.values()) endpoint.http.shutdown();
        }
    }
}
