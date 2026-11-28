package dev.mcvp.agent;

import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;

import java.io.*;
import java.lang.instrument.Instrumentation;
import java.lang.reflect.*;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.*;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.Executors;

/**
 * Universal Minecraft JVM Agent — ZERO compile-time dependency on Minecraft, NeoForge, Forge, or Fabric.
 * Attaches via -javaagent:mcvp-agent.jar=port=25580,botId=bot-1 on ANY Minecraft version & mod loader.
 * Dynamically discovers the game ClassLoader, Minecraft client singleton, loaded mods, registries,
 * and exposes HTTP + MCP JSON-RPC + Groovy execute_code.
 */
public final class UniversalMcAgent {
    private static volatile Instrumentation instrumentation;
    private static volatile String botId = "bot-1";
    private static volatile String host = "127.0.0.1";
    private static volatile int port = 25580;
    private static volatile String mode = "human_copilot";
    private static volatile String humanPolicy = "assist_merge";
    private static final Map<String, Object> SHARED_STATE = new ConcurrentHashMap<>();
    private static HttpServer server;

    public static void premain(String agentArgs, Instrumentation inst) {
        instrumentation = inst;
        parseArgs(agentArgs);
        startServer();
    }

    public static void agentmain(String agentArgs, Instrumentation inst) {
        premain(agentArgs, inst);
    }

    private static void parseArgs(String agentArgs) {
        botId = System.getProperty("mcvp.botId", botId);
        host = System.getProperty("mcvp.host", host);
        mode = System.getProperty("mcvp.mode", mode);
        humanPolicy = System.getProperty("mcvp.humanPolicy", humanPolicy);
        try {
            port = Integer.parseInt(System.getProperty("mcvp.port", String.valueOf(port)));
        } catch (Exception ignored) {}

        if (agentArgs != null && !agentArgs.isBlank()) {
            for (String part : agentArgs.split(",")) {
                String[] kv = part.split("=", 2);
                if (kv.length != 2) continue;
                String k = kv[0].trim();
                String v = kv[1].trim();
                switch (k) {
                    case "botId" -> botId = v;
                    case "host" -> host = v;
                    case "port" -> {
                        try { port = Integer.parseInt(v); } catch (Exception ignored) {}
                    }
                    case "mode" -> mode = v;
                    case "humanPolicy" -> humanPolicy = v;
                }
            }
        }
    }

    private static synchronized void startServer() {
        if (server != null) return;
        try {
            server = HttpServer.create(new InetSocketAddress(host, port), 64);
            server.setExecutor(Executors.newCachedThreadPool(r -> {
                Thread t = new Thread(r, "mcvp-agent-http");
                t.setDaemon(true);
                return t;
            }));
            server.createContext("/api/health", UniversalMcAgent::handleHealth);
            server.createContext("/api/status", UniversalMcAgent::handleStatus);
            server.createContext("/api/call/", UniversalMcAgent::handleCall);
            server.createContext("/api/execute_code", UniversalMcAgent::handleExecuteCode);
            server.createContext("/api/mode", UniversalMcAgent::handleMode);
            server.start();
            System.out.println("[MCVP-Agent] Universal JVM agent listening on http://" + host + ":" + port + " (botId=" + botId + ")");
        } catch (IOException e) {
            System.err.println("[MCVP-Agent] Failed to bind port " + port + ": " + e);
        }
    }

    // === Dynamic Game Discovery (Vanilla / NeoForge / Forge / Fabric / Quilt, any MC version) ===
    private static Class<?> findMinecraftClass() {
        if (instrumentation == null) return null;
        String[] candidates = {
                "net.minecraft.client.Minecraft",
                "net.minecraft.class_310" // Fabric Intermediary
        };
        for (Class<?> cls : instrumentation.getAllLoadedClasses()) {
            String name = cls.getName();
            for (String c : candidates) {
                if (name.equals(c)) return cls;
            }
        }
        return null;
    }

    private static Object getMinecraftInstance() {
        Class<?> mcCls = findMinecraftClass();
        if (mcCls == null) return null;
        // Try standard static getters: getInstance(), method_1551() (Fabric), getMinecraft() (legacy)
        for (String mName : new String[]{"getInstance", "method_1551", "getMinecraft"}) {
            try {
                Method m = mcCls.getDeclaredMethod(mName);
                m.setAccessible(true);
                Object inst = m.invoke(null);
                if (inst != null) return inst;
            } catch (Throwable ignored) {}
        }
        // Fallback: static field of type mcCls
        for (Field f : mcCls.getDeclaredFields()) {
            if (Modifier.isStatic(f.getModifiers()) && f.getType() == mcCls) {
                try {
                    f.setAccessible(true);
                    Object inst = f.get(null);
                    if (inst != null) return inst;
                } catch (Throwable ignored) {}
            }
        }
        return null;
    }

    private static ClassLoader getGameClassLoader() {
        Class<?> mcCls = findMinecraftClass();
        if (mcCls != null && mcCls.getClassLoader() != null) {
            return mcCls.getClassLoader();
        }
        return Thread.currentThread().getContextClassLoader();
    }

    private static Object readFieldByNames(Object target, String... names) {
        if (target == null) return null;
        Class<?> c = target.getClass();
        while (c != null && c != Object.class) {
            for (String n : names) {
                try {
                    Field f = c.getDeclaredField(n);
                    f.setAccessible(true);
                    return f.get(target);
                } catch (Throwable ignored) {}
            }
            c = c.getSuperclass();
        }
        return null;
    }

    private static Object invokeNoArgByNames(Object target, String... names) {
        if (target == null) return null;
        for (String n : names) {
            try {
                Method m = target.getClass().getMethod(n);
                return m.invoke(target);
            } catch (Throwable ignored) {}
        }
        return null;
    }

    private static List<Map<String, Object>> discoverLoadedMods() {
        List<Map<String, Object>> mods = new ArrayList<>();
        if (instrumentation == null) return mods;
        ClassLoader cl = getGameClassLoader();

        // 1. Try NeoForge / Forge ModList
        for (String clsName : new String[]{"net.neoforged.fml.ModList", "net.minecraftforge.fml.ModList"}) {
            try {
                Class<?> modListCls = Class.forName(clsName, false, cl);
                Object ml = modListCls.getMethod("get").invoke(null);
                if (ml != null) {
                    Collection<?> list = (Collection<?>) modListCls.getMethod("getMods").invoke(ml);
                    for (Object info : list) {
                        Map<String, Object> m = new LinkedHashMap<>();
                        m.put("loader", clsName.contains("neoforged") ? "neoforge" : "forge");
                        m.put("modId", String.valueOf(invokeNoArgByNames(info, "getModId")));
                        m.put("displayName", String.valueOf(invokeNoArgByNames(info, "getDisplayName")));
                        m.put("version", String.valueOf(invokeNoArgByNames(info, "getVersion")));
                        mods.add(m);
                    }
                    if (!mods.isEmpty()) return mods;
                }
            } catch (Throwable ignored) {}
        }

        // 2. Try FabricLoader
        try {
            Class<?> flCls = Class.forName("net.fabricmc.loader.api.FabricLoader", false, cl);
            Object fl = flCls.getMethod("getInstance").invoke(null);
            Collection<?> containers = (Collection<?>) flCls.getMethod("getAllMods").invoke(fl);
            for (Object container : containers) {
                Object meta = invokeNoArgByNames(container, "getMetadata");
                if (meta != null) {
                    Map<String, Object> m = new LinkedHashMap<>();
                    m.put("loader", "fabric");
                    m.put("modId", String.valueOf(invokeNoArgByNames(meta, "getId")));
                    m.put("displayName", String.valueOf(invokeNoArgByNames(meta, "getName")));
                    m.put("version", String.valueOf(invokeNoArgByNames(meta, "getVersion")));
                    mods.add(m);
                }
            }
        } catch (Throwable ignored) {}

        return mods;
    }

    private static Map<String, Object> buildStatus() {
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("ok", true);
        out.put("backend", "universal_jvm_agent");
        out.put("botId", botId);
        out.put("host", host);
        out.put("port", port);
        out.put("mode", mode);
        out.put("humanPolicy", humanPolicy);
        out.put("javaVersion", System.getProperty("java.version"));

        Object mc = getMinecraftInstance();
        out.put("mcDiscovered", mc != null);
        if (mc != null) {
            out.put("mcClass", mc.getClass().getName());
            Object player = readFieldByNames(mc, "player", "field_1724", "thePlayer");
            Object level = readFieldByNames(mc, "level", "field_1687", "theWorld");
            Object screen = readFieldByNames(mc, "screen", "field_1755", "currentScreen");
            out.put("inGame", player != null && level != null);
            out.put("screen", screen == null ? null : screen.getClass().getSimpleName());
            if (player != null) {
                Object nameObj = invokeNoArgByNames(player, "getName", "method_5477");
                if (nameObj != null) {
                    Object str = invokeNoArgByNames(nameObj, "getString", "method_10851");
                    out.put("playerName", str != null ? str.toString() : nameObj.toString());
                }
                Object x = invokeNoArgByNames(player, "getX", "method_23317");
                Object y = invokeNoArgByNames(player, "getY", "method_23318");
                Object z = invokeNoArgByNames(player, "getZ", "method_23321");
                if (x != null && y != null && z != null) {
                    Map<String, Object> pos = new LinkedHashMap<>();
                    pos.put("x", x); pos.put("y", y); pos.put("z", z);
                    out.put("pos", pos);
                }
                Object hp = invokeNoArgByNames(player, "getHealth", "method_6032");
                if (hp != null) out.put("health", hp);
            }
        }
        return out;
    }

    private static Map<String, Object> executeGroovy(String code) {
        Map<String, Object> out = new LinkedHashMap<>();
        if (code == null || code.isBlank()) {
            out.put("ok", false);
            out.put("error", "code is empty");
            return out;
        }
        long t0 = System.currentTimeMillis();
        StringWriter stdoutBuf = new StringWriter();
        PrintWriter pw = new PrintWriter(stdoutBuf, true);

        ClassLoader gameCl = getGameClassLoader();
        ClassLoader agentCl = UniversalMcAgent.class.getClassLoader();
        // Combined ClassLoader: sees BOTH game/mod classes AND Groovy runtime in agent!
        ClassLoader combinedCl = new ClassLoader(agentCl) {
            @Override
            protected Class<?> findClass(String name) throws ClassNotFoundException {
                if (gameCl != null) {
                    return gameCl.loadClass(name);
                }
                throw new ClassNotFoundException(name);
            }
        };

        ClassLoader prev = Thread.currentThread().getContextClassLoader();
        try {
            Thread.currentThread().setContextClassLoader(combinedCl);
            Class<?> bindingCls = Class.forName("groovy.lang.Binding", true, combinedCl);
            Class<?> shellCls = Class.forName("groovy.lang.GroovyShell", true, combinedCl);
            Object binding = bindingCls.getDeclaredConstructor().newInstance();
            Method setVar = bindingCls.getMethod("setVariable", String.class, Object.class);

            Object mc = getMinecraftInstance();
            Object player = readFieldByNames(mc, "player", "field_1724", "thePlayer");
            Object level = readFieldByNames(mc, "level", "field_1687", "theWorld");
            Object screen = readFieldByNames(mc, "screen", "field_1755", "currentScreen");

            setVar.invoke(binding, "mc", mc);
            setVar.invoke(binding, "player", player);
            setVar.invoke(binding, "level", level);
            setVar.invoke(binding, "screen", screen);
            setVar.invoke(binding, "inst", instrumentation);
            setVar.invoke(binding, "gameClassLoader", gameCl);
            setVar.invoke(binding, "state", SHARED_STATE);
            setVar.invoke(binding, "out", pw);

            Constructor<?> shellCtor = shellCls.getConstructor(ClassLoader.class, bindingCls);
            Object shell = shellCtor.newInstance(combinedCl, binding);
            Method eval = shellCls.getMethod("evaluate", String.class);
            Object result = eval.invoke(shell, code);
            pw.flush();

            out.put("ok", true);
            out.put("result", result == null ? null : String.valueOf(result));
            out.put("resultType", result == null ? "null" : result.getClass().getName());
            out.put("stdout", stdoutBuf.toString());
            out.put("durationMs", System.currentTimeMillis() - t0);
            return out;
        } catch (Throwable t) {
            Throwable cause = (t instanceof InvocationTargetException ite && ite.getCause() != null) ? ite.getCause() : t;
            pw.flush();
            StringWriter sw = new StringWriter();
            cause.printStackTrace(new PrintWriter(sw));
            out.put("ok", false);
            out.put("error", cause.toString());
            out.put("stackTrace", sw.toString().substring(0, Math.min(3500, sw.toString().length())));
            out.put("stdout", stdoutBuf.toString());
            out.put("durationMs", System.currentTimeMillis() - t0);
            return out;
        } finally {
            Thread.currentThread().setContextClassLoader(prev);
        }
    }

    private static Map<String, Object> inspectClass(String className, String query) {
        Map<String, Object> out = new LinkedHashMap<>();
        try {
            ClassLoader cl = getGameClassLoader();
            Class<?> cls = Class.forName(className.trim(), false, cl != null ? cl : UniversalMcAgent.class.getClassLoader());
            String q = query == null ? "" : query.toLowerCase(Locale.ROOT);
            out.put("ok", true);
            out.put("name", cls.getName());
            out.put("superclass", cls.getSuperclass() == null ? null : cls.getSuperclass().getName());
            List<String> fields = new ArrayList<>();
            for (Field f : cls.getDeclaredFields()) {
                if (!q.isEmpty() && !f.getName().toLowerCase(Locale.ROOT).contains(q)) continue;
                fields.add(Modifier.toString(f.getModifiers()) + " " + f.getType().getSimpleName() + " " + f.getName());
                if (fields.size() >= 120) break;
            }
            List<String> methods = new ArrayList<>();
            for (Method m : cls.getDeclaredMethods()) {
                if (!q.isEmpty() && !m.getName().toLowerCase(Locale.ROOT).contains(q)) continue;
                methods.add(Modifier.toString(m.getModifiers()) + " " + m.getReturnType().getSimpleName() + " " + m.getName() + "(" + m.getParameterCount() + ")");
                if (methods.size() >= 150) break;
            }
            out.put("fields", fields);
            out.put("methods", methods);
        } catch (Throwable t) {
            out.put("ok", false);
            out.put("error", t.toString());
        }
        return out;
    }

    private static Map<String, Object> searchLoadedClasses(String query, int limit) {
        Map<String, Object> out = new LinkedHashMap<>();
        List<String> found = new ArrayList<>();
        String q = query == null ? "" : query.toLowerCase(Locale.ROOT);
        if (instrumentation != null) {
            for (Class<?> c : instrumentation.getAllLoadedClasses()) {
                String n = c.getName();
                if (q.isEmpty() || n.toLowerCase(Locale.ROOT).contains(q)) {
                    found.add(n);
                    if (found.size() >= Math.min(200, Math.max(1, limit))) break;
                }
            }
        }
        out.put("ok", true);
        out.put("classes", found);
        return out;
    }

    // === HTTP Handlers ===
    private static void handleHealth(HttpExchange ex) throws IOException {
        if (corsOptions(ex)) return;
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("ok", true);
        m.put("backend", "universal_jvm_agent");
        m.put("botId", botId);
        m.put("port", port);
        m.put("mode", mode);
        sendJson(ex, 200, m);
    }

    private static void handleStatus(HttpExchange ex) throws IOException {
        if (corsOptions(ex)) return;
        sendJson(ex, 200, buildStatus());
    }

    private static void handleMode(HttpExchange ex) throws IOException {
        if (corsOptions(ex)) return;
        Map<String, String> body = parseFlatJson(readBody(ex));
        if (body.containsKey("mode")) mode = body.get("mode");
        if (body.containsKey("humanPolicy")) humanPolicy = body.get("humanPolicy");
        sendJson(ex, 200, buildStatus());
    }

    private static void handleExecuteCode(HttpExchange ex) throws IOException {
        if (corsOptions(ex)) return;
        Map<String, String> body = parseFlatJson(readBody(ex));
        sendJson(ex, 200, executeGroovy(body.getOrDefault("code", "")));
    }

    private static void handleCall(HttpExchange ex) throws IOException {
        if (corsOptions(ex)) return;
        String path = ex.getRequestURI().getPath();
        String tool = path.substring("/api/call/".length());
        Map<String, String> body = parseFlatJson(readBody(ex));
        Map<String, Object> res;
        switch (tool) {
            case "get_status" -> res = buildStatus();
            case "set_mode" -> {
                if (body.containsKey("mode")) mode = body.get("mode");
                if (body.containsKey("humanPolicy")) humanPolicy = body.get("humanPolicy");
                res = buildStatus();
            }
            case "list_mods" -> {
                res = new LinkedHashMap<>();
                List<Map<String, Object>> mods = discoverLoadedMods();
                res.put("ok", true);
                res.put("count", mods.size());
                res.put("mods", mods);
            }
            case "inspect_class" -> res = inspectClass(body.getOrDefault("className", ""), body.getOrDefault("query", ""));
            case "search_classes" -> res = searchLoadedClasses(body.getOrDefault("query", ""), 80);
            case "execute_code" -> res = executeGroovy(body.getOrDefault("code", ""));
            default -> {
                res = new LinkedHashMap<>();
                res.put("ok", false);
                res.put("error", "Tool '" + tool + "' not handled natively by universal agent; handled by Python adapter");
                res.put("fallbackToPython", true);
            }
        }
        sendJson(ex, 200, res);
    }

    private static boolean corsOptions(HttpExchange ex) throws IOException {
        ex.getResponseHeaders().set("Access-Control-Allow-Origin", "*");
        ex.getResponseHeaders().set("Access-Control-Allow-Methods", "GET, POST, OPTIONS");
        ex.getResponseHeaders().set("Access-Control-Allow-Headers", "Content-Type");
        if ("OPTIONS".equalsIgnoreCase(ex.getRequestMethod())) {
            ex.sendResponseHeaders(204, -1);
            ex.close();
            return true;
        }
        return false;
    }

    private static String readBody(HttpExchange ex) throws IOException {
        try (InputStream is = ex.getRequestBody()) {
            return new String(is.readAllBytes(), StandardCharsets.UTF_8);
        }
    }

    private static void sendJson(HttpExchange ex, int status, Object obj) throws IOException {
        byte[] bytes = toJson(obj).getBytes(StandardCharsets.UTF_8);
        ex.getResponseHeaders().set("Content-Type", "application/json; charset=utf-8");
        ex.sendResponseHeaders(status, bytes.length);
        try (OutputStream os = ex.getResponseBody()) {
            os.write(bytes);
        }
    }

    // Minimal zero-dependency JSON parser for flat string/number/bool payloads (and "code" multiline strings)
    private static Map<String, String> parseFlatJson(String raw) {
        Map<String, String> map = new LinkedHashMap<>();
        if (raw == null) return map;
        int i = 0, n = raw.length();
        while (i < n) {
            int kStart = raw.indexOf('"', i);
            if (kStart < 0) break;
            StringBuilder key = new StringBuilder();
            i = readJsonString(raw, kStart + 1, key);
            while (i < n && Character.isWhitespace(raw.charAt(i))) i++;
            if (i >= n || raw.charAt(i) != ':') continue;
            i++;
            while (i < n && Character.isWhitespace(raw.charAt(i))) i++;
            if (i >= n) break;
            if (raw.charAt(i) == '"') {
                StringBuilder val = new StringBuilder();
                i = readJsonString(raw, i + 1, val);
                map.put(key.toString(), val.toString());
            } else {
                int vStart = i;
                while (i < n && raw.charAt(i) != ',' && raw.charAt(i) != '}') i++;
                map.put(key.toString(), raw.substring(vStart, i).trim());
            }
        }
        return map;
    }

    private static int readJsonString(String s, int idx, StringBuilder out) {
        int n = s.length();
        while (idx < n) {
            char c = s.charAt(idx++);
            if (c == '"') return idx;
            if (c == '\\' && idx < n) {
                char e = s.charAt(idx++);
                switch (e) {
                    case 'n' -> out.append('\n');
                    case 'r' -> out.append('\r');
                    case 't' -> out.append('\t');
                    case '"' -> out.append('"');
                    case '\\' -> out.append('\\');
                    case 'u' -> {
                        if (idx + 4 <= n) {
                            out.append((char) Integer.parseInt(s.substring(idx, idx + 4), 16));
                            idx += 4;
                        }
                    }
                    default -> out.append(e);
                }
            } else {
                out.append(c);
            }
        }
        return idx;
    }

    private static String toJson(Object obj) {
        if (obj == null) return "null";
        if (obj instanceof Boolean || obj instanceof Number) return obj.toString();
        if (obj instanceof CharSequence cs) return quote(cs.toString());
        if (obj instanceof Map<?, ?> map) {
            StringBuilder sb = new StringBuilder("{");
            boolean first = true;
            for (Map.Entry<?, ?> e : map.entrySet()) {
                if (!first) sb.append(',');
                first = false;
                sb.append(quote(String.valueOf(e.getKey()))).append(':').append(toJson(e.getValue()));
            }
            return sb.append('}').toString();
        }
        if (obj instanceof Iterable<?> it) {
            StringBuilder sb = new StringBuilder("[");
            boolean first = true;
            for (Object item : it) {
                if (!first) sb.append(',');
                first = false;
                sb.append(toJson(item));
            }
            return sb.append(']').toString();
        }
        return quote(String.valueOf(obj));
    }

    private static String quote(String s) {
        StringBuilder sb = new StringBuilder("\"");
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            switch (c) {
                case '"' -> sb.append("\\\"");
                case '\\' -> sb.append("\\\\");
                case '\n' -> sb.append("\\n");
                case '\r' -> sb.append("\\r");
                case '\t' -> sb.append("\\t");
                default -> {
                    if (c < 0x20) sb.append(String.format("\\u%04x", (int) c));
                    else sb.append(c);
                }
            }
        }
        return sb.append('"').toString();
    }
}
