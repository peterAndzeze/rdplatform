import com.sun.source.tree.*;
import com.sun.source.util.*;
import javax.lang.model.element.*;
import javax.lang.model.type.*;
import javax.lang.model.util.Types;
import javax.tools.*;
import java.io.*;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.util.*;

/** Trusted parser run by rule_java. Inputs are memory buffers, never class files or executable scripts. */
public final class RuleTrace extends TreePathScanner<Void, ExecutableElement> {
    private static final class Source extends SimpleJavaFileObject {
        final String code;
        Source(int index, String file, String text) {
            super(URI.create("mem:///unit" + index + "/" + file), Kind.SOURCE);
            code = text;
        }
        @Override public CharSequence getCharContent(boolean ignoreEncodingErrors) { return code; }
    }

    private final Trees trees;
    private final Types types;
    private final CompilationUnitTree unit;
    private final int index;
    private final String code;
    private static boolean RUNTIME;
    private static javax.lang.model.util.Elements elements;
    private static final StringBuilder output = new StringBuilder();

    private RuleTrace(Trees trees, Types types, CompilationUnitTree unit, int index, String code) {
        this.trees = trees;
        this.types = types;
        this.unit = unit;
        this.index = index;
        this.code = code;
    }

    private static void emit(String... values) {
        output.append(String.join("\t", values)).append('\n');
        if (output.length() > 750_000) throw new IllegalStateException();
    }

    // Printing an element directly can export arbitrary text from type-use annotations.
    private static String typeName(TypeMirror type) {
        if (type instanceof ArrayType a) return typeName(a.getComponentType()) + "[]";
        if (type instanceof DeclaredType d) return ((TypeElement)d.asElement()).getQualifiedName().toString();
        if (type.getKind().isPrimitive()) return type.getKind().name().toLowerCase(Locale.ROOT);
        throw new IllegalArgumentException();
    }

    private String signature(ExecutableElement e) {
        var params = new StringJoiner(",", "(", ")");
        for (var p : e.getParameters()) params.add(typeName(types.erasure(p.asType())));
        var owner = (TypeElement)e.getEnclosingElement();
        return owner.getQualifiedName() + "." + e.getSimpleName() + params;
    }

    private long start(Tree t) {
        return trees.getSourcePositions().getStartPosition(unit, t);
    }

    private String line(Tree t) {
        return Long.toString(unit.getLineMap().getLineNumber(start(t)));
    }

    @Override public Void visitMethod(MethodTree method, ExecutableElement ignored) {
        if (method.getBody() == null || method.getReturnType() == null) return null;
        if (!(trees.getElement(getCurrentPath()) instanceof ExecutableElement current)) return null;
        emit("method", Integer.toString(index), signature(current),
             Boolean.toString(current.getModifiers().contains(Modifier.PUBLIC)));
        if (RUNTIME) {
            // A matching method name alone never proves that a dynamic target
            // implements the actual interface at the call site.
            var owner = (TypeElement) current.getEnclosingElement();
            for (var parent : types.directSupertypes(owner.asType())) {
                if (!(types.asElement(parent) instanceof TypeElement type)) continue;
                for (var base : elements.getAllMembers(type)) {
                    if (base instanceof ExecutableElement m && elements.overrides(current, m, owner)) {
                        emit("override", signature(current), signature(m));
                    }
                }
            }
        }
        var body = method.getBody().getStatements();
        if (body.size() == 1 && body.get(0) instanceof ReturnTree ret && ret.getExpression() != null) {
            decision(current, ret.getExpression());
        }
        scan(method.getBody(), current);
        return null;
    }

    // Deferred calls and a disabled branch do not establish a direct call.
    @Override public Void visitLambdaExpression(LambdaExpressionTree t, ExecutableElement current) { return null; }
    @Override public Void visitClass(ClassTree t, ExecutableElement current) {
        return current == null ? super.visitClass(t, null) : null;
    }

    private static final Set<String> RULE_INPUTS =
        Set.of("orderQty", "cancelledQty", "acceptedAt", "paidAt", "expiresAt");

    // Javac can resolve a call even if arguments with identical types have been swapped.
    private static boolean consistentInputs(MethodInvocationTree call, ExecutableElement callee) {
        var args = call.getArguments();
        var params = callee.getParameters();
        for (int i = 0; i < Math.min(args.size(), params.size()); i++) {
            String param = params.get(i).getSimpleName().toString();
            if (!RULE_INPUTS.contains(param)) continue;
            var arg = unbox(args.get(i));
            String input;
            if (arg instanceof IdentifierTree id) input = id.getName().toString();
            else if (arg instanceof MemberSelectTree field) input = field.getIdentifier().toString();
            else return false;
            if (RULE_INPUTS.contains(input) && !input.equals(param)) return false;
        }
        return true;
    }

    @Override public Void visitMethodInvocation(MethodInvocationTree tree, ExecutableElement caller) {
        if (caller == null || !(trees.getElement(getCurrentPath()) instanceof ExecutableElement callee)) return null;
        var flags = callee.getModifiers();
        boolean bound = flags.contains(Modifier.STATIC) || flags.contains(Modifier.PRIVATE)
                || flags.contains(Modifier.FINAL) || callee.getEnclosingElement().getModifiers().contains(Modifier.FINAL);
        boolean excluded = false;
        for (TreePath p = getCurrentPath().getParentPath(); p != null && !(p.getLeaf() instanceof MethodTree); p = p.getParentPath()) {
            if (p.getLeaf() instanceof IfTree branch && unbox(branch.getCondition()) instanceof LiteralTree
                    || p.getLeaf() instanceof ConditionalExpressionTree || p.getLeaf() instanceof CaseTree
                    || p.getLeaf() instanceof WhileLoopTree || p.getLeaf() instanceof ForLoopTree
                    || p.getLeaf() instanceof AssertTree) excluded = true;
        }
        if (RUNTIME && !excluded && consistentInputs(tree, callee)) {
            emit("site", signature(caller), signature(callee), line(tree.getMethodSelect()),
                 bound ? "bound" : "virtual");
        }
        if (trees.getPath(callee) != null) {
            boolean discarded = getCurrentPath().getParentPath().getLeaf() instanceof ExpressionStatementTree
                    && callee.getReturnType().getKind() != TypeKind.VOID;
            String tag = bound && !excluded && !discarded && consistentInputs(tree, callee) ? "edge" : "excluded";
            emit(tag, signature(caller), signature(callee), line(tree.getMethodSelect()));
        }
        return super.visitMethodInvocation(tree, caller);
    }

    private static ExpressionTree unbox(ExpressionTree expr) {
        while (expr instanceof ParenthesizedTree p) expr = p.getExpression();
        return expr;
    }

    private static boolean input(ExecutableElement method, String name) {
        return method.getParameters().stream().anyMatch(p -> p.getSimpleName().contentEquals(name));
    }

    private void decision(ExecutableElement method, ExpressionTree value) {
        String name = method.getSimpleName().toString().toLowerCase(Locale.ROOT);
        String kind, operator = "return";
        ExpressionTree token = unbox(value);
        if (name.matches(".*refund.*days") && token.getKind() == Tree.Kind.INT_LITERAL) {
            kind = "refund";
        } else if (name.matches(".*release(stock|inventory|qty|quantity)?")
                && token instanceof IdentifierTree && input(method, "orderQty") && input(method, "cancelledQty")) {
            kind = "stock";
        } else if ((name.contains("coupon") || name.contains("voucher"))
                && token instanceof BinaryTree compare && input(method, "acceptedAt") && input(method, "paidAt")
                && input(method, "expiresAt")) {
            // Strict cutoff. A changed comparison direction or newly inclusive boundary is not a time-field repair.
            boolean reversed = compare.getKind() == Tree.Kind.GREATER_THAN;
            if (!reversed && compare.getKind() != Tree.Kind.LESS_THAN) return;
            ExpressionTree expiry = unbox(reversed ? compare.getLeftOperand() : compare.getRightOperand());
            if (!(expiry instanceof IdentifierTree id) || !id.getName().contentEquals("expiresAt")) return;
            token = unbox(reversed ? compare.getRightOperand() : compare.getLeftOperand());
            if (!(token instanceof IdentifierTree)) return;
            operator = compare.getKind().name();
            kind = "coupon";
        } else return;
        int from = Math.toIntExact(start(token));
        int end = Math.toIntExact(trees.getSourcePositions().getEndPosition(unit, token));
        int first = Math.toIntExact(unit.getLineMap().getStartPosition(unit.getLineMap().getLineNumber(from)));
        String actual = code.substring(from, end);
        if (!actual.matches("[a-zA-Z0-9]+")) return;
        emit("decision", signature(method), kind, operator, line(token),
             Integer.toString(code.codePointCount(first, from)), actual);
    }

    public static void main(String[] args) throws Exception {
        RUNTIME = args.length == 1 && args[0].equals("runtime");
        var input = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.US_ASCII));
        var sources = new ArrayList<Source>();
        for (String line; (line = input.readLine()) != null;) {
            var pair = line.split("\t", -1);
            var text = new String(Base64.getDecoder().decode(pair[1]), StandardCharsets.UTF_8);
            sources.add(new Source(sources.size(), pair[0], text));
        }
        var compiler = ToolProvider.getSystemJavaCompiler();
        var diagnostics = new DiagnosticCollector<JavaFileObject>();
        try (var files = compiler.getStandardFileManager(diagnostics, Locale.ROOT, StandardCharsets.UTF_8)) {
            files.setLocation(StandardLocation.CLASS_PATH, List.of());
            files.setLocation(StandardLocation.SOURCE_PATH, List.of());
            files.setLocation(StandardLocation.ANNOTATION_PROCESSOR_PATH, List.of());
            var flags = List.of("-proc:none", "-implicit:none", "-Xlint:none", "-Xmaxerrs", "8");
            var task = (JavacTask)compiler.getTask(null, files, diagnostics, flags, null, sources);
            var units = task.parse();
            task.analyze(); // resolve overloads, no generate(), no annotation processors
            if (diagnostics.getDiagnostics().stream().anyMatch(d -> d.getKind() == Diagnostic.Kind.ERROR)) {
                System.exit(2);
            }
            var trees = Trees.instance(task);
            elements = task.getElements();
            for (var unit : units) {
                String file = unit.getSourceFile().toUri().getPath();
                int index = Integer.parseInt(file.substring(5, file.indexOf('/', 5)));
                new RuleTrace(trees, task.getTypes(), unit, index, sources.get(index).code).scan(unit, null);
            }
            System.out.print(output);
        }
    }
}
