import java.util.Arrays;

final class NetworkOrders implements NetworkRpc.Business {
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
        return new NetworkRpc.Receipt(payload, answer, units, amount);
    }

    public static void main(String[] args) throws java.io.IOException {
        NetworkRpc.serve(args[0], new NetworkOrders());
    }
}
