package rd;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.CyclicBarrier;
import java.util.concurrent.TimeUnit;

import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.boot.web.servlet.context.ServletWebServerApplicationContext;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;

@SpringBootApplication
@RestController
public class Application {
    private final EffectService service;
    private final ConcurrentHashMap<String, CyclicBarrier> races = new ConcurrentHashMap<>();

    public Application(EffectService service) {
        this.service = service;
    }

    public static void main(String[] args) throws Exception {
        var context = (ServletWebServerApplicationContext) SpringApplication.run(Application.class, args);
        context.getBean(EffectService.class).recover();
        Files.writeString(Path.of("boot.port"), Integer.toString(context.getWebServer().getPort()));
    }

    record Command(String operation_id, long amount, String fault) {}

    @PostMapping("/apply")
    public ResponseEntity<Void> apply(@RequestHeader("X-Sandbox") String token, @RequestBody Command body)
            throws Exception {
        if (!token.equals(System.getenv("RD_TOKEN"))) return ResponseEntity.status(403).build();
        if (body.operation_id() == null || !body.operation_id().matches("[a-zA-Z0-9-]{1,64}")
                || body.amount() < 1 || body.amount() > 1_000_000_000_000L
                || !Set.of("", "duplicate", "rollback", "restart").contains(body.fault())) {
            return ResponseEntity.badRequest().build();
        }
        // A queue of sequential requests cannot satisfy a concurrent trial.
        if ("duplicate".equals(body.fault())) {
            var race = races.computeIfAbsent(body.operation_id(), key -> new CyclicBarrier(4));
            try {
                race.await(8, TimeUnit.SECONDS);
            } finally {
                races.remove(body.operation_id(), race);
            }
        }
        String status = service.apply(body.operation_id(), body.amount(),
                "rollback".equals(body.fault()), "restart".equals(body.fault()));
        return ResponseEntity.status(switch (status) {
            case "rolled-back" -> 409;
            case "paused" -> 202;
            case "applied", "duplicate" -> 200;
            default -> 500;
        }).build();
    }
}
