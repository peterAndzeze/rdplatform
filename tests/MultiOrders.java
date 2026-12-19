import java.util.Arrays;

// Return both each service's decision and its dry quote, even when no effect is allowed.
final class MultiOrders implements NetworkRpc.Business {
    public NetworkRpc.Receipt apply(String role, String payload) {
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
                boolean release = accepted && Stock.canRelease(age, days, count, total);
                units = release ? count : 0;
                answer = (release ? 1 : 0) + "," + StockRemainder.after(total, count);
            }
            case "settlement" -> {
                if (Settlement.cancel() != days) throw new IllegalStateException();
                boolean refund = accepted && Settlement.canRefund(age, days, count, total);
                int quote = SettlementQuote.value(unit, total, count);
                amount = refund ? quote : 0;
                answer = (refund ? 1 : 0) + "," + quote;
            }
            case "reminders" -> {
                if (Reminders.cancel() != days) throw new IllegalStateException();
                int planned = Reminders.validAt(age, days, count) ? 1 : 0;
                amount = ReminderValue.value(unit, total, count);
                // Defer notifications on disagreement. Report the local decision so
                // upstream discrepancies cannot be mistaken for a third faulty project.
                boolean reconciled = accepted && a[6] == 1 && a[7] == total-count && a[8] == 1 && a[9] == amount;
                units = reconciled ? planned : 0;
                answer = planned + "," + amount;
            }
            default -> throw new IllegalArgumentException();
        }
        return new NetworkRpc.Receipt(payload, answer, units, amount);
    }

    public static void main(String[] args) throws java.io.IOException {
        NetworkRpc.serve(args[0], new MultiOrders());
    }
}
