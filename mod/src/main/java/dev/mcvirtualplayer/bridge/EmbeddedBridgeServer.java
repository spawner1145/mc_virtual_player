package dev.mcvirtualplayer.bridge;

import com.google.gson.*;
import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import dev.mcvirtualplayer.config.BotRuntimeConfig;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.Executors;

public final class EmbeddedBridgeServer {
    private static final Logger LOGGER = LoggerFactory.getLogger("McVirtualPlayerBridge");
    private static final String MCP_PROTOCOL_VERSION = "2024-11-05";

    private HttpServer server;
    private final Map<String, OutputStream> sseClients = new ConcurrentHashMap<>();

    public synchronized void start() {
        if (server != null) return;
        BotRuntimeConfig cfg = BotRuntimeConfig.get();
        try {
            server = HttpServer.create(new InetSocketAddress(cfg.getHost(), cfg.getPort()), 64);
            server.setExecutor(Executors.newCachedThreadPool(r -> {
                Thread t = new Thread(r, "mcvp-bridge-worker");
                t.setDaemon(true);
                return t;
            }));

            server.createContext("/api/health", this::handleHealth);
            server.createContext("/api/status", this::handleStatus);
            server.createContext("/api/tools", this::handleListTools);
            server.createContext("/api/call/", this::handleCallTool);
            server.createContext("/api/execute_code", this::handleExecuteCode);
            server.createContext("/api/mode", this::handleMode);
            server.createContext("/mcp", this::handleMcpHttp);
            server.createContext("/sse", this::handleSse);
            server.createContext("/messages", this::handleSseMessages);

            server.start();
            LOGGER.info("[MCVP] Bridge & MCP server started on http://{}:{} (botId={}, mode={})",
                    cfg.getHost(), cfg.getPort(), cfg.getBotId(), cfg.getMode());
        } catch (IOException e) {
            LOGGER.error("[MCVP] Failed to start bridge server on {}:{}", cfg.getHost(), cfg.getPort(), e);
        }
    }

    public synchronized void stop() {
        if (server != null) {
            server.stop(0);
            server = null;
        }
        sseClients.clear();
    }

    private void addCors(HttpExchange ex) {
        ex.getResponseHeaders().set("Access-Control-Allow-Origin", "*");
        ex.getResponseHeaders().set("Access-Control-Allow-Methods", "GET, POST, OPTIONS");
        ex.getResponseHeaders().set("Access-Control-Allow-Headers", "Content-Type, Authorization, Mcp-Session-Id");
    }

    private boolean handleOptions(HttpExchange ex) throws IOException {
        addCors(ex);
        if ("OPTIONS".equalsIgnoreCase(ex.getRequestMethod())) {
            ex.sendResponseHeaders(204, -1);
            ex.close();
            return true;
        }
        return false;
    }

    private void sendJson(HttpExchange ex, int status, JsonElement body) throws IOException {
        addCors(ex);
        byte[] bytes = JsonUtil.GSON.toJson(body).getBytes(StandardCharsets.UTF_8);
        ex.getResponseHeaders().set("Content-Type", "application/json; charset=utf-8");
        ex.sendResponseHeaders(status, bytes.length);
        try (OutputStream os = ex.getResponseBody()) {
            os.write(bytes);
        }
    }

    private JsonObject readJsonBody(HttpExchange ex) throws IOException {
        try (InputStream is = ex.getRequestBody()) {
            String raw = new String(is.readAllBytes(), StandardCharsets.UTF_8).trim();
            if (raw.isEmpty()) return new JsonObject();
            JsonElement parsed = JsonParser.parseString(raw);
            return parsed.isJsonObject() ? parsed.getAsJsonObject() : new JsonObject();
        } catch (Exception e) {
            return new JsonObject();
        }
    }

    private void handleHealth(HttpExchange ex) throws IOException {
        if (handleOptions(ex)) return;
        BotRuntimeConfig cfg = BotRuntimeConfig.get();
        JsonObject o = new JsonObject();
        o.addProperty("ok", true);
        o.addProperty("botId", cfg.getBotId());
        o.addProperty("port", cfg.getPort());
        o.addProperty("mode", cfg.getMode());
        o.addProperty("timestampMs", System.currentTimeMillis());
        sendJson(ex, 200, o);
    }

    private void handleStatus(HttpExchange ex) throws IOException {
        if (handleOptions(ex)) return;
        sendJson(ex, 200, ToolRegistry.get().callTool("get_status", new JsonObject()));
    }

    private void handleListTools(HttpExchange ex) throws IOException {
        if (handleOptions(ex)) return;
        JsonObject o = new JsonObject();
        o.addProperty("ok", true);
        o.add("tools", ToolRegistry.get().listToolsJson());
        sendJson(ex, 200, o);
    }

    private void handleCallTool(HttpExchange ex) throws IOException {
        if (handleOptions(ex)) return;
        String path = ex.getRequestURI().getPath();
        String toolName = path.substring("/api/call/".length());
        if (toolName.endsWith("/")) toolName = toolName.substring(0, toolName.length() - 1);
        JsonObject args = readJsonBody(ex);
        JsonObject result = ToolRegistry.get().callTool(toolName, args);
        sendJson(ex, 200, result);
    }

    private void handleExecuteCode(HttpExchange ex) throws IOException {
        if (handleOptions(ex)) return;
        JsonObject args = readJsonBody(ex);
        sendJson(ex, 200, ToolRegistry.get().callTool("execute_code", args));
    }

    private void handleMode(HttpExchange ex) throws IOException {
        if (handleOptions(ex)) return;
        if ("GET".equalsIgnoreCase(ex.getRequestMethod())) {
            sendJson(ex, 200, ToolRegistry.get().callTool("get_status", new JsonObject()));
            return;
        }
        JsonObject args = readJsonBody(ex);
        sendJson(ex, 200, ToolRegistry.get().callTool("set_mode", args));
    }

    // === Standard MCP JSON-RPC 2.0 Streamable HTTP ===
    private void handleMcpHttp(HttpExchange ex) throws IOException {
        if (handleOptions(ex)) return;
        if ("GET".equalsIgnoreCase(ex.getRequestMethod())) {
            JsonObject info = new JsonObject();
            info.addProperty("protocol", "mcp-jsonrpc-2.0");
            info.addProperty("botId", BotRuntimeConfig.get().getBotId());
            info.addProperty("endpoint", "/mcp");
            info.addProperty("sseEndpoint", "/sse");
            sendJson(ex, 200, info);
            return;
        }
        JsonObject req = readJsonBody(ex);
        JsonObject resp = processMcpRequest(req);
        if (resp == null) {
            addCors(ex);
            ex.sendResponseHeaders(202, -1);
            ex.close();
            return;
        }
        sendJson(ex, 200, resp);
    }

    // === Standard MCP Legacy SSE Transport ===
    private void handleSse(HttpExchange ex) throws IOException {
        if (handleOptions(ex)) return;
        String sessionId = UUID.randomUUID().toString();
        ex.getResponseHeaders().set("Content-Type", "text/event-stream; charset=utf-8");
        ex.getResponseHeaders().set("Cache-Control", "no-cache");
        ex.getResponseHeaders().set("Connection", "keep-alive");
        ex.sendResponseHeaders(200, 0);

        OutputStream os = ex.getResponseBody();
        sseClients.put(sessionId, os);
        try {
            String initEvent = "event: endpoint\ndata: /messages?sessionId=" + sessionId + "\n\n";
            os.write(initEvent.getBytes(StandardCharsets.UTF_8));
            os.flush();
            while (server != null) {
                Thread.sleep(15000);
                os.write(": keepalive\n\n".getBytes(StandardCharsets.UTF_8));
                os.flush();
            }
        } catch (Exception ignored) {
        } finally {
            sseClients.remove(sessionId);
            try { os.close(); } catch (IOException ignored) {}
        }
    }

    private void handleSseMessages(HttpExchange ex) throws IOException {
        if (handleOptions(ex)) return;
        String query = ex.getRequestURI().getQuery();
        String sessionId = null;
        if (query != null) {
            for (String part : query.split("&")) {
                if (part.startsWith("sessionId=")) {
                    sessionId = part.substring("sessionId=".length());
                }
            }
        }
        JsonObject req = readJsonBody(ex);
        JsonObject resp = processMcpRequest(req);
        if (resp != null && sessionId != null) {
            OutputStream sseOut = sseClients.get(sessionId);
            if (sseOut != null) {
                String payload = "event: message\ndata: " + JsonUtil.GSON.toJson(resp) + "\n\n";
                synchronized (sseOut) {
                    sseOut.write(payload.getBytes(StandardCharsets.UTF_8));
                    sseOut.flush();
                }
            }
        }
        JsonObject ack = new JsonObject();
        ack.addProperty("accepted", true);
        sendJson(ex, 202, ack);
    }

    private JsonObject processMcpRequest(JsonObject req) {
        String method = JsonUtil.getString(req, "method", "");
        JsonElement id = req.get("id");
        JsonObject params = req.has("params") && req.get("params").isJsonObject()
                ? req.getAsJsonObject("params")
                : new JsonObject();

        // Notifications have no id and expect no response
        if (method.startsWith("notifications/")) {
            return null;
        }

        JsonObject response = new JsonObject();
        response.addProperty("jsonrpc", "2.0");
        if (id != null) response.add("id", id);

        switch (method) {
            case "initialize" -> {
                JsonObject result = new JsonObject();
                result.addProperty("protocolVersion", MCP_PROTOCOL_VERSION);
                JsonObject caps = new JsonObject();
                caps.add("tools", new JsonObject());
                caps.add("resources", new JsonObject());
                result.add("capabilities", caps);
                JsonObject serverInfo = new JsonObject();
                serverInfo.addProperty("name", "mc-virtual-player-" + BotRuntimeConfig.get().getBotId());
                serverInfo.addProperty("version", "0.1.0");
                result.add("serverInfo", serverInfo);
                response.add("result", result);
            }
            case "ping" -> response.add("result", new JsonObject());
            case "tools/list" -> {
                JsonObject result = new JsonObject();
                result.add("tools", ToolRegistry.get().listToolsJson());
                response.add("result", result);
            }
            case "tools/call" -> {
                String name = JsonUtil.getString(params, "name", "");
                JsonObject toolArgs = params.has("arguments") && params.get("arguments").isJsonObject()
                        ? params.getAsJsonObject("arguments")
                        : new JsonObject();
                JsonObject toolResult = ToolRegistry.get().callTool(name, toolArgs);

                JsonArray content = new JsonArray();
                if ("capture_screenshot".equals(name) && JsonUtil.getBoolean(toolResult, "ok", false) && toolResult.has("base64")) {
                    JsonObject img = new JsonObject();
                    img.addProperty("type", "image");
                    img.addProperty("data", toolResult.get("base64").getAsString());
                    img.addProperty("mimeType", "image/png");
                    content.add(img);

                    JsonObject meta = toolResult.deepCopy();
                    meta.remove("base64");
                    JsonObject txt = new JsonObject();
                    txt.addProperty("type", "text");
                    txt.addProperty("text", JsonUtil.GSON.toJson(meta));
                    content.add(txt);
                } else {
                    JsonObject txt = new JsonObject();
                    txt.addProperty("type", "text");
                    txt.addProperty("text", JsonUtil.GSON.toJson(toolResult));
                    content.add(txt);
                }

                JsonObject result = new JsonObject();
                result.add("content", content);
                result.addProperty("isError", !JsonUtil.getBoolean(toolResult, "ok", true));
                response.add("result", result);
            }
            case "resources/list" -> {
                JsonArray resources = new JsonArray();
                addResource(resources, "mcvp://status", "Bot Status", "Current virtual player status and mode");
                addResource(resources, "mcvp://player", "Player State", "Live player position, stats, attributes, effects");
                addResource(resources, "mcvp://inventory", "Player Inventory", "Hotbar, main inventory, armor, open container");
                addResource(resources, "mcvp://mods", "Loaded Mods", "All NeoForge mods loaded in this client");
                addResource(resources, "mcvp://keybindings", "Keybindings", "All vanilla and mod-registered KeyMappings");
                JsonObject result = new JsonObject();
                result.add("resources", resources);
                response.add("result", result);
            }
            case "resources/read" -> {
                String uri = JsonUtil.getString(params, "uri", "");
                JsonObject payload = switch (uri) {
                    case "mcvp://status" -> ToolRegistry.get().callTool("get_status", new JsonObject());
                    case "mcvp://player" -> ToolRegistry.get().callTool("get_player_state", new JsonObject());
                    case "mcvp://inventory" -> ToolRegistry.get().callTool("get_inventory", new JsonObject());
                    case "mcvp://mods" -> ToolRegistry.get().callTool("list_mods", new JsonObject());
                    case "mcvp://keybindings" -> ToolRegistry.get().callTool("list_keybindings", new JsonObject());
                    default -> {
                        JsonObject err = new JsonObject();
                        err.addProperty("error", "Unknown resource URI: " + uri);
                        yield err;
                    }
                };
                JsonObject item = new JsonObject();
                item.addProperty("uri", uri);
                item.addProperty("mimeType", "application/json");
                item.addProperty("text", JsonUtil.GSON.toJson(payload));
                JsonArray contents = new JsonArray();
                contents.add(item);
                JsonObject result = new JsonObject();
                result.add("contents", contents);
                response.add("result", result);
            }
            default -> {
                JsonObject err = new JsonObject();
                err.addProperty("code", -32601);
                err.addProperty("message", "Method not found: " + method);
                response.add("error", err);
            }
        }
        return response;
    }

    private static void addResource(JsonArray arr, String uri, String name, String desc) {
        JsonObject r = new JsonObject();
        r.addProperty("uri", uri);
        r.addProperty("name", name);
        r.addProperty("description", desc);
        r.addProperty("mimeType", "application/json");
        arr.add(r);
    }
}
