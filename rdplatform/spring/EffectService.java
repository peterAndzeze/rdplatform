package rd;

import com.fasterxml.jackson.databind.ObjectMapper;
import java.io.IOException;
import java.net.HttpURLConnection;
import java.net.Proxy;
import java.net.SocketTimeoutException;
import java.net.URI;
import java.util.UUID;
import org.springframework.dao.DuplicateKeyException;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.support.TransactionTemplate;

@Service
public class EffectService {
    private final JdbcTemplate db;
    private final TransactionTemplate transaction;
    private final ObjectMapper mapper;

    public EffectService(JdbcTemplate db, TransactionTemplate transaction, ObjectMapper mapper) {
        this.db = db;
        this.transaction = transaction;
        this.mapper = mapper;
        db.execute("CREATE TABLE IF NOT EXISTS ledger (dedup VARCHAR(64) PRIMARY KEY, " +
                "operation_id VARCHAR(64) NOT NULL, amount BIGINT NOT NULL) ENGINE=InnoDB");
        db.execute("CREATE TABLE IF NOT EXISTS outbox (dedup VARCHAR(64) PRIMARY KEY, " +
                "operation_id VARCHAR(64) NOT NULL, amount BIGINT NOT NULL, " +
                "acknowledged BOOLEAN DEFAULT FALSE, timed_out INT DEFAULT 0) ENGINE=InnoDB");
    }

    record Pending(String dedup, String operation, long amount) {}
    record Delivery(String operation_id, String key, long amount) {}

    public String apply(String operation, long amount, boolean rollback, boolean pause) throws IOException {
        String dedup = operation;
        boolean committed;
        try {
            committed = transaction.execute(status -> {
                db.update("INSERT INTO ledger VALUES (?, ?, ?)", dedup, operation, amount);
                db.update("INSERT INTO outbox (dedup, operation_id, amount) VALUES (?, ?, ?)", dedup, operation, amount);
                if (rollback) status.setRollbackOnly();
                return !status.isRollbackOnly();
            });
        } catch (DuplicateKeyException existing) {
            return "duplicate";
        }
        if (committed && !pause) publish(new Pending(dedup, operation, amount));
        if (!committed) return "rolled-back";
        return pause ? "paused" : "applied";
    }

    public void recover() throws IOException {
        var rows = db.query("SELECT dedup, operation_id, amount FROM outbox WHERE acknowledged = 0",
                (r, i) -> new Pending(r.getString(1), r.getString(2), r.getLong(3)));
        for (Pending row : rows) publish(row);
    }

    private void publish(Pending row) throws IOException {
        for (int attempt = 1; ; attempt++) {
            String key = row.operation();
            var request = new Delivery(row.operation(), key, row.amount());
            try {
                send(mapper.writeValueAsBytes(request));
            } catch (SocketTimeoutException timeout) {
                db.update("UPDATE outbox SET timed_out = timed_out + 1 WHERE dedup = ?", row.dedup());
                if (attempt >= 2) throw timeout;
                continue;
            }
            db.update("UPDATE outbox SET acknowledged = 1 WHERE dedup = ?", row.dedup());
            return;
        }
    }

    private void send(byte[] bytes) throws IOException {
        var endpoint = URI.create(System.getenv("RD_RECEIVER")).toURL();
        var client = (HttpURLConnection) endpoint.openConnection(Proxy.NO_PROXY);
        client.setInstanceFollowRedirects(false);
        client.setRequestMethod("POST");
        client.setRequestProperty("Content-Type", "application/json");
        client.setRequestProperty("Connection", "close");
        client.setDoOutput(true);
        client.setFixedLengthStreamingMode(bytes.length);
        client.setConnectTimeout(3000);
        client.setReadTimeout(500);
        try {
            try (var stream = client.getOutputStream()) { stream.write(bytes); }
            if (client.getResponseCode() != 200) throw new IOException("receiver did not confirm");
        } finally {
            client.disconnect();
        }
    }
}
