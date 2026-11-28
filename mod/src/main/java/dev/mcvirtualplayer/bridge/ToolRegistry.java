package dev.mcvirtualplayer.bridge;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import dev.mcvirtualplayer.config.BotRuntimeConfig;
import dev.mcvirtualplayer.control.ActionExecutor;
import dev.mcvirtualplayer.control.InputController;
import dev.mcvirtualplayer.control.PathNavigator;
import dev.mcvirtualplayer.perception.ModIntrospector;
import dev.mcvirtualplayer.perception.ScreenshotCapturer;
import dev.mcvirtualplayer.perception.WorldPerception;
import dev.mcvirtualplayer.script.GroovyEngine;
import net.minecraft.client.Minecraft;

import java.util.LinkedHashMap;
import java.util.Map;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.TimeUnit;
import java.util.function.Function;

public final class ToolRegistry {
    public record ToolSpec(
            String name,
            String description,
            JsonObject inputSchema,
            boolean runOnClientThread,
            Function<JsonObject, JsonObject> handler
    ) {}

    private static final ToolRegistry INSTANCE = new ToolRegistry();
    private final Map<String, ToolSpec> tools = new LinkedHashMap<>();

    private ToolRegistry() {
        registerAll();
    }

    public static ToolRegistry get() {
        return INSTANCE;
    }

    public JsonArray listToolsJson() {
        JsonArray arr = new JsonArray();
        for (ToolSpec spec : tools.values()) {
            JsonObject o = new JsonObject();
            o.addProperty("name", spec.name());
            o.addProperty("description", spec.description());
            o.add("inputSchema", spec.inputSchema());
            arr.add(o);
        }
        return arr;
    }

    public JsonObject callTool(String name, JsonObject args) {
        ToolSpec spec = tools.get(name);
        if (spec == null) {
            JsonObject err = new JsonObject();
            err.addProperty("ok", false);
            err.addProperty("error", "Unknown tool: " + name);
            return err;
        }
        JsonObject safeArgs = args == null ? new JsonObject() : args;
        long timeoutMs = Math.max(2000L, Math.min(60000L, JsonUtil.getLong(safeArgs, "timeoutMs", 15000L)));
        boolean onMain = spec.runOnClientThread();
        if (safeArgs.has("onClientThread")) {
            onMain = JsonUtil.getBoolean(safeArgs, "onClientThread", onMain);
        }

        if (!onMain) {
            try {
                return spec.handler().apply(safeArgs);
            } catch (Throwable t) {
                return errorJson(t);
            }
        }

        Minecraft mc = Minecraft.getInstance();
        if (mc == null) {
            JsonObject err = new JsonObject();
            err.addProperty("ok", false);
            err.addProperty("error", "Minecraft client instance is not initialized");
            return err;
        }
        if (mc.isSameThread()) {
            try {
                return spec.handler().apply(safeArgs);
            } catch (Throwable t) {
                return errorJson(t);
            }
        }

        CompletableFuture<JsonObject> fut = new CompletableFuture<>();
        mc.execute(() -> {
            try {
                fut.complete(spec.handler().apply(safeArgs));
            } catch (Throwable t) {
                fut.complete(errorJson(t));
            }
        });
        try {
            return fut.get(timeoutMs, TimeUnit.MILLISECONDS);
        } catch (Throwable t) {
            return errorJson(t);
        }
    }

    private static JsonObject errorJson(Throwable t) {
        JsonObject err = new JsonObject();
        err.addProperty("ok", false);
        err.addProperty("error", t.toString());
        return err;
    }

    private void reg(String name, String desc, JsonObject schema, boolean onMain, Function<JsonObject, JsonObject> fn) {
        tools.put(name, new ToolSpec(name, desc, schema, onMain, fn));
    }

    private static JsonObject schema(Object... props) {
        JsonObject root = new JsonObject();
        root.addProperty("type", "object");
        JsonObject properties = new JsonObject();
        for (int i = 0; i + 2 < props.length; i += 3) {
            String key = (String) props[i];
            String type = (String) props[i + 1];
            String desc = (String) props[i + 2];
            JsonObject p = new JsonObject();
            p.addProperty("type", type);
            p.addProperty("description", desc);
            properties.add(key, p);
        }
        root.add("properties", properties);
        return root;
    }

    private void registerAll() {
        // === Category A: Runtime, Mode & Session ===
        reg("get_status", "Get virtual player bot status, runtime mode (human_copilot/self_iterate), human input state, game phase, and current screen.",
                schema(), false, args -> buildStatus(Minecraft.getInstance()));

        reg("set_mode", "Switch bot runtime mode between human_copilot (player + AI simultaneously), lazy_mcp (passive MCP standby, responds on demand without proactive AI loops), and self_iterate (autonomous MCP loop).",
                schema(
                        "mode", "string", "human_copilot, lazy_mcp, or self_iterate",
                        "humanPolicy", "string", "assist_merge, yield_on_human, or ai_full",
                        "humanYieldMs", "integer", "Milliseconds to yield to human input in yield_on_human policy",
                        "preventMouseGrab", "boolean", "Prevent window from locking OS mouse cursor (recommended for multi-open)",
                        "backgroundActive", "boolean", "Allow virtual actions even while Minecraft window is unfocused"
                ), true, args -> {
                    BotRuntimeConfig cfg = BotRuntimeConfig.get();
                    if (args.has("mode")) cfg.setMode(JsonUtil.getString(args, "mode", cfg.getMode()));
                    if (args.has("humanPolicy")) cfg.setHumanPolicy(JsonUtil.getString(args, "humanPolicy", cfg.getHumanPolicy()));
                    if (args.has("humanYieldMs")) cfg.setHumanYieldMs(JsonUtil.getLong(args, "humanYieldMs", cfg.getHumanYieldMs()));
                    if (args.has("preventMouseGrab")) cfg.setPreventMouseGrab(JsonUtil.getBoolean(args, "preventMouseGrab", cfg.isPreventMouseGrab()));
                    if (args.has("backgroundActive")) cfg.setBackgroundActive(JsonUtil.getBoolean(args, "backgroundActive", cfg.isBackgroundActive()));
                    Minecraft mc = Minecraft.getInstance();
                    mc.updateTitle();
                    if (cfg.isPreventMouseGrab() && mc.mouseHandler != null && mc.mouseHandler.isMouseGrabbed()) {
                        mc.mouseHandler.releaseMouse();
                    }
                    return buildStatus(mc);
                });

        reg("enter_standby", "Stop all active movement/navigation/mining/held keys and put the bot into quiet passive standby (ideal for lazy_mcp mode once a task finishes).",
                schema("reason", "string", "Optional standby note"), true, args -> {
                    InputController.get().stopAll();
                    Minecraft mc = Minecraft.getInstance();
                    if (mc.mouseHandler != null && mc.mouseHandler.isMouseGrabbed() && BotRuntimeConfig.get().isPreventMouseGrab()) {
                        mc.mouseHandler.releaseMouse();
                    }
                    JsonObject r = buildStatus(mc);
                    r.addProperty("standby", true);
                    r.addProperty("reason", JsonUtil.getString(args, "reason", "idle"));
                    return r;
                });

        reg("connect_server", "Connect the Minecraft client to a multiplayer server (host or host:port).",
                schema(
                        "address", "string", "Server address, e.g. 127.0.0.1:25565 or play.example.com",
                        "name", "string", "Optional display name for the server"
                ), true, args -> ActionExecutor.get().connectServer(
                        Minecraft.getInstance(),
                        JsonUtil.getString(args, "address", ""),
                        JsonUtil.getString(args, "name", "")
                ));

        reg("disconnect", "Disconnect from current multiplayer server or singleplayer world back to TitleScreen.",
                schema(), true, args -> ActionExecutor.get().disconnect(Minecraft.getInstance()));

        reg("join_singleplayer", "List local singleplayer worlds or open one by folder/world name.",
                schema(
                        "worldName", "string", "World folder or display name to open (omit to list worlds)",
                        "listOnly", "boolean", "If true, only list available worlds"
                ), true, args -> ActionExecutor.get().joinSingleplayer(
                        Minecraft.getInstance(),
                        JsonUtil.getString(args, "worldName", ""),
                        JsonUtil.getBoolean(args, "listOnly", false)
                ));

        reg("open_lan", "Open the current singleplayer world to LAN (supports onlineMode=false so all offline multi-opened bots can join with zero invalid-session errors).",
                schema(
                        "port", "integer", "Optional TCP port (0 = auto-pick available port)",
                        "gameMode", "string", "survival, creative, adventure, spectator (default survival)",
                        "allowCommands", "boolean", "Allow cheats/commands (default true)",
                        "onlineMode", "boolean", "Require Mojang online auth (default false for offline bots)"
                ), true, args -> ActionExecutor.get().openLan(
                        Minecraft.getInstance(),
                        JsonUtil.getInt(args, "port", 0),
                        JsonUtil.getString(args, "gameMode", "survival"),
                        JsonUtil.getBoolean(args, "allowCommands", true),
                        JsonUtil.getBoolean(args, "onlineMode", false)
                ));

        reg("respawn", "Respawn the player if dead.",
                schema(), true, args -> ActionExecutor.get().respawn(Minecraft.getInstance()));

        // === Category B: Perception & Observation ===
        reg("get_player_state", "Read full player telemetry: position, rotation, health, food, effects, vanilla & mod attributes, crosshair target, held items.",
                schema(), true, args -> WorldPerception.get().getPlayerState(Minecraft.getInstance()));

        reg("get_inventory", "Inspect player hotbar, inventory items, armor, offhand, and open container menu slots.",
                schema(), true, args -> WorldPerception.get().getInventory(Minecraft.getInstance()));

        reg("get_nearby_entities", "Find nearby entities/mobs/players with distance, health, class, and held items.",
                schema(
                        "radius", "number", "Search radius in blocks (default 32, max 128)",
                        "typeFilter", "string", "Substring filter on entity type id (e.g. zombie, villager, modid)",
                        "nameFilter", "string", "Substring filter on entity display name",
                        "hostileOnly", "boolean", "Only return hostile enemies",
                        "playersOnly", "boolean", "Only return players",
                        "limit", "integer", "Max results (default 50)"
                ), true, args -> WorldPerception.get().getNearbyEntities(
                        Minecraft.getInstance(),
                        JsonUtil.getDouble(args, "radius", 32.0),
                        JsonUtil.getString(args, "typeFilter", null),
                        JsonUtil.getString(args, "nameFilter", null),
                        JsonUtil.getBoolean(args, "hostileOnly", false),
                        JsonUtil.getBoolean(args, "playersOnly", false),
                        JsonUtil.getInt(args, "limit", 50)
                ));

        reg("scan_blocks", "Scan nearby blocks within radius matching a substring or exact block id (vanilla or modded).",
                schema(
                        "radius", "integer", "Search radius in blocks (default 14, max 40)",
                        "query", "string", "Substring filter on block id (e.g. ore, log, chest, crafting)",
                        "exactId", "string", "Exact block ResourceLocation id",
                        "limit", "integer", "Max results (default 60)"
                ), true, args -> WorldPerception.get().scanBlocks(
                        Minecraft.getInstance(),
                        JsonUtil.getInt(args, "radius", 14),
                        JsonUtil.getString(args, "query", null),
                        JsonUtil.getString(args, "exactId", null),
                        JsonUtil.getInt(args, "limit", 60)
                ));

        reg("get_block_at", "Inspect block state, properties, light level, and BlockEntity NBT at coordinates (x, y, z).",
                schema(
                        "x", "integer", "Block X coordinate",
                        "y", "integer", "Block Y coordinate",
                        "z", "integer", "Block Z coordinate"
                ), true, args -> WorldPerception.get().getBlockAt(
                        Minecraft.getInstance(),
                        JsonUtil.getInt(args, "x", 0),
                        JsonUtil.getInt(args, "y", 0),
                        JsonUtil.getInt(args, "z", 0)
                ));

        reg("get_world_info", "Read dimension, time, weather, difficulty, server info, and online tab-list players.",
                schema(), true, args -> WorldPerception.get().getWorldInfo(Minecraft.getInstance()));

        reg("get_chat_history", "Read recent chat and system messages received by this client.",
                schema(
                        "limit", "integer", "Max messages to return (default 40)",
                        "sinceId", "integer", "Only return messages with id > sinceId"
                ), false, args -> WorldPerception.get().getChatHistory(
                        JsonUtil.getInt(args, "limit", 40),
                        JsonUtil.getLong(args, "sinceId", 0L)
                ));

        reg("get_screen_info", "Inspect the currently open GUI Screen (vanilla or mod screen), including widgets/buttons and container slots.",
                schema(), true, args -> WorldPerception.get().getScreenInfo(Minecraft.getInstance()));

        reg("capture_screenshot", "Capture the live Minecraft client framebuffer as a base64 PNG image.",
                schema(
                        "maxWidth", "integer", "Optional max width to downscale to (default 854)",
                        "maxHeight", "integer", "Optional max height to downscale to (default 480)"
                ), true, args -> ScreenshotCapturer.capture(
                        Minecraft.getInstance(),
                        JsonUtil.getInt(args, "maxWidth", 854),
                        JsonUtil.getInt(args, "maxHeight", 480)
                ));

        // === Category C: Movement & Navigation ===
        reg("set_movement", "Control continuous player movement inputs (forward, strafe, jump, sneak, sprint) for durationTicks.",
                schema(
                        "forward", "number", "-1 (back) to 1 (forward)",
                        "strafe", "number", "-1 (right) to 1 (left)",
                        "jump", "boolean", "Hold jump",
                        "sneak", "boolean", "Hold sneak",
                        "sprint", "boolean", "Sprint while moving forward",
                        "durationTicks", "integer", "Ticks to hold (20 ticks = 1 sec; 0 = hold until stopped)"
                ), true, args -> {
                    InputController.get().setMovement(
                            (float) JsonUtil.getDouble(args, "forward", 0.0),
                            (float) JsonUtil.getDouble(args, "strafe", 0.0),
                            JsonUtil.getBoolean(args, "jump", false),
                            JsonUtil.getBoolean(args, "sneak", false),
                            JsonUtil.getBoolean(args, "sprint", false),
                            JsonUtil.getInt(args, "durationTicks", 20)
                    );
                    JsonObject r = new JsonObject();
                    r.addProperty("ok", true);
                    return r;
                });

        reg("stop_movement", "Stop all active movement, navigation, held keys, and mining tasks.",
                schema(), true, args -> {
                    InputController.get().stopAll();
                    JsonObject r = new JsonObject();
                    r.addProperty("ok", true);
                    return r;
                });

        reg("look_at", "Aim player view at coordinates (x,y,z), an entityId, or explicit yaw/pitch angles.",
                schema(
                        "x", "number", "Target X",
                        "y", "number", "Target Y",
                        "z", "number", "Target Z",
                        "entityId", "integer", "Target entity id to look at",
                        "yaw", "number", "Explicit yaw angle",
                        "pitch", "number", "Explicit pitch angle (-90..90)",
                        "speed", "number", "Max degrees per tick (default 360 = instant)"
                ), true, args -> ActionExecutor.get().lookAt(
                        Minecraft.getInstance(),
                        args.has("x") ? JsonUtil.getDouble(args, "x", 0) : null,
                        args.has("y") ? JsonUtil.getDouble(args, "y", 0) : null,
                        args.has("z") ? JsonUtil.getDouble(args, "z", 0) : null,
                        args.has("entityId") ? JsonUtil.getInt(args, "entityId", -1) : null,
                        args.has("yaw") ? (float) JsonUtil.getDouble(args, "yaw", 0) : null,
                        args.has("pitch") ? (float) JsonUtil.getDouble(args, "pitch", 0) : null,
                        (float) JsonUtil.getDouble(args, "speed", 360.0)
                ));

        reg("navigate_to", "Autonomously walk/sprint/jump/swim toward target coordinates (x,y,z) or follow an entityId.",
                schema(
                        "x", "number", "Destination X",
                        "y", "number", "Destination Y",
                        "z", "number", "Destination Z",
                        "entityId", "integer", "Optional entityId to follow instead of fixed coordinates",
                        "range", "number", "Arrival distance tolerance in blocks (default 1.6)",
                        "sprint", "boolean", "Whether to sprint (default true)",
                        "timeoutTicks", "integer", "Max ticks before timeout (default 400)"
                ), true, args -> {
                    double range = JsonUtil.getDouble(args, "range", 1.6);
                    boolean sprint = JsonUtil.getBoolean(args, "sprint", true);
                    int timeout = JsonUtil.getInt(args, "timeoutTicks", 400);
                    if (args.has("entityId")) {
                        PathNavigator.get().followEntity(JsonUtil.getInt(args, "entityId", -1), range, sprint, timeout);
                    } else {
                        PathNavigator.get().navigateTo(
                                JsonUtil.getDouble(args, "x", 0),
                                JsonUtil.getDouble(args, "y", 0),
                                JsonUtil.getDouble(args, "z", 0),
                                range, sprint, timeout
                        );
                    }
                    JsonObject r = PathNavigator.get().getStatusJson(Minecraft.getInstance());
                    r.addProperty("ok", true);
                    return r;
                });

        reg("get_navigation_status", "Check current navigation progress, remaining distance, and mining status.",
                schema(), true, args -> {
                    JsonObject r = PathNavigator.get().getStatusJson(Minecraft.getInstance());
                    r.addProperty("miningStatus", ActionExecutor.get().getMiningStatus());
                    r.addProperty("ok", true);
                    return r;
                });

        // === Category D: Player Actions & Interactions ===
        reg("attack", "Attack an entity by entityId (auto-aims) or swing/attack crosshair target.",
                schema(
                        "entityId", "integer", "Optional entity id to attack",
                        "aim", "boolean", "Auto-aim before attacking (default true)"
                ), true, args -> ActionExecutor.get().attack(
                        Minecraft.getInstance(),
                        args.has("entityId") ? JsonUtil.getInt(args, "entityId", -1) : null,
                        JsonUtil.getBoolean(args, "aim", true)
                ));

        reg("use_item", "Right-click use held item (supports holdTicks for eating, bows, shields, and mod charged abilities).",
                schema(
                        "hand", "string", "MAIN_HAND or OFF_HAND (default MAIN_HAND)",
                        "holdTicks", "integer", "Ticks to hold right-click (default 1; use ~35 for eating)"
                ), true, args -> ActionExecutor.get().useItem(
                        Minecraft.getInstance(),
                        JsonUtil.getString(args, "hand", "MAIN_HAND"),
                        JsonUtil.getInt(args, "holdTicks", 1)
                ));

        reg("mine_block", "Aim at block (x, y, z) and continuously mine it until broken.",
                schema(
                        "x", "integer", "Block X",
                        "y", "integer", "Block Y",
                        "z", "integer", "Block Z",
                        "face", "string", "Block face: up, down, north, south, east, west (default up)",
                        "timeoutTicks", "integer", "Max ticks to mine (default 200)"
                ), true, args -> ActionExecutor.get().mineBlock(
                        Minecraft.getInstance(),
                        JsonUtil.getInt(args, "x", 0),
                        JsonUtil.getInt(args, "y", 0),
                        JsonUtil.getInt(args, "z", 0),
                        JsonUtil.getString(args, "face", "up"),
                        JsonUtil.getInt(args, "timeoutTicks", 200)
                ));

        reg("place_block", "Place a block against neighbor (x, y, z) on the given face (optionally selecting slot or itemId first).",
                schema(
                        "x", "integer", "Support block X",
                        "y", "integer", "Support block Y",
                        "z", "integer", "Support block Z",
                        "face", "string", "Face to place against: up, down, north, south, east, west (default up)",
                        "hand", "string", "MAIN_HAND or OFF_HAND",
                        "slot", "integer", "Optional hotbar slot 0..8",
                        "itemId", "string", "Optional item id substring to select from hotbar"
                ), true, args -> ActionExecutor.get().placeOrInteractBlock(
                        Minecraft.getInstance(),
                        JsonUtil.getInt(args, "x", 0),
                        JsonUtil.getInt(args, "y", 0),
                        JsonUtil.getInt(args, "z", 0),
                        JsonUtil.getString(args, "face", "up"),
                        JsonUtil.getString(args, "hand", "MAIN_HAND"),
                        args.has("slot") ? JsonUtil.getInt(args, "slot", 0) : null,
                        JsonUtil.getString(args, "itemId", null)
                ));

        reg("interact_block", "Right-click/activate block at (x, y, z) (doors, chests, levers, crafting tables, mod machines).",
                schema(
                        "x", "integer", "Block X",
                        "y", "integer", "Block Y",
                        "z", "integer", "Block Z",
                        "face", "string", "Face (default up)",
                        "hand", "string", "MAIN_HAND or OFF_HAND"
                ), true, args -> ActionExecutor.get().placeOrInteractBlock(
                        Minecraft.getInstance(),
                        JsonUtil.getInt(args, "x", 0),
                        JsonUtil.getInt(args, "y", 0),
                        JsonUtil.getInt(args, "z", 0),
                        JsonUtil.getString(args, "face", "up"),
                        JsonUtil.getString(args, "hand", "MAIN_HAND"),
                        null, null
                ));

        reg("interact_entity", "Right-click interact with an entity (villager, horse, mod NPC).",
                schema(
                        "entityId", "integer", "Entity id",
                        "hand", "string", "MAIN_HAND or OFF_HAND"
                ), true, args -> ActionExecutor.get().interactEntity(
                        Minecraft.getInstance(),
                        JsonUtil.getInt(args, "entityId", -1),
                        JsonUtil.getString(args, "hand", "MAIN_HAND")
                ));

        reg("select_hotbar", "Select a hotbar slot (0..8) or find an item in hotbar by id/name substring.",
                schema(
                        "slot", "integer", "Hotbar index 0..8",
                        "itemId", "string", "Item id or name substring"
                ), true, args -> ActionExecutor.get().selectHotbar(
                        Minecraft.getInstance(),
                        args.has("slot") ? JsonUtil.getInt(args, "slot", 0) : null,
                        JsonUtil.getString(args, "itemId", null)
                ));

        reg("inventory_click", "Click a slot in the player inventory or open container menu (supports PICKUP, QUICK_MOVE, SWAP, THROW).",
                schema(
                        "slotIndex", "integer", "Container menu slot index",
                        "button", "integer", "Mouse button (0=left, 1=right, or hotbar 0..8 for SWAP)",
                        "clickType", "string", "PICKUP, QUICK_MOVE, SWAP, THROW, QUICK_CRAFT, PICKUP_ALL"
                ), true, args -> ActionExecutor.get().inventoryClick(
                        Minecraft.getInstance(),
                        JsonUtil.getInt(args, "slotIndex", 0),
                        JsonUtil.getInt(args, "button", 0),
                        JsonUtil.getString(args, "clickType", "PICKUP")
                ));

        reg("drop_item", "Drop currently held item or swap main/offhand.",
                schema(
                        "action", "string", "drop or swap_offhand (default drop)",
                        "all", "boolean", "Drop entire stack if true (default false)"
                ), true, args -> ActionExecutor.get().dropOrSwap(
                        Minecraft.getInstance(),
                        JsonUtil.getString(args, "action", "drop"),
                        JsonUtil.getBoolean(args, "all", false)
                ));

        reg("send_chat", "Send a chat message or execute a slash command (prefix with /).",
                schema("message", "string", "Chat text or /command"), true,
                args -> ActionExecutor.get().sendChat(Minecraft.getInstance(), JsonUtil.getString(args, "message", "")));

        reg("screen_action", "Interact with any open Minecraft or Mod GUI Screen including TitleScreen and ESC PauseScreen (open_pause, close/resume, click_widget, click_xy, type_text, key_press).",
                schema(
                        "action", "string", "open_pause, close, resume, click_widget, click_xy, type_text, or key_press",
                        "widgetIndex", "integer", "Widget index from get_screen_info",
                        "widgetText", "string", "Substring of button/widget label",
                        "x", "number", "Screen X for click_xy",
                        "y", "number", "Screen Y for click_xy",
                        "button", "integer", "Mouse button (default 0)",
                        "text", "string", "Text to type for type_text",
                        "keyCode", "integer", "GLFW key code for key_press (e.g. 256=ESC, 257=ENTER)"
                ), true, args -> ActionExecutor.get().screenAction(
                        Minecraft.getInstance(),
                        JsonUtil.getString(args, "action", ""),
                        args.has("widgetIndex") ? JsonUtil.getInt(args, "widgetIndex", 0) : null,
                        JsonUtil.getString(args, "widgetText", null),
                        args.has("x") ? JsonUtil.getDouble(args, "x", 0) : null,
                        args.has("y") ? JsonUtil.getDouble(args, "y", 0) : null,
                        args.has("button") ? JsonUtil.getInt(args, "button", 0) : null,
                        JsonUtil.getString(args, "text", null),
                        args.has("keyCode") ? JsonUtil.getInt(args, "keyCode", 256) : null
                ));

        reg("trigger_keybind", "Trigger ANY vanilla or mod-registered KeyMapping (click, hold, or release). Discover names via list_keybindings.",
                schema(
                        "keyName", "string", "KeyMapping name or substring (e.g. key.inventory, or any mod skill key)",
                        "action", "string", "click, hold, or release (default click)",
                        "durationTicks", "integer", "For hold: ticks to hold (0 = indefinite until release)"
                ), true, args -> ActionExecutor.get().triggerKeybind(
                        Minecraft.getInstance(),
                        JsonUtil.getString(args, "keyName", ""),
                        JsonUtil.getString(args, "action", "click"),
                        JsonUtil.getInt(args, "durationTicks", 1)
                ));

        // === Category E: Deep Mod Introspection ===
        reg("list_mods", "List all loaded NeoForge mods with modId, displayName, version, and description.",
                schema("query", "string", "Optional search filter"), false,
                args -> ModIntrospector.get().listMods(JsonUtil.getString(args, "query", null)));

        reg("query_registry", "Read ANY vanilla or mod-registered registry entries (items, blocks, entity_types, mob_effects, enchantments, menus, attributes, custom mod registries). Pass registry='list_registries' to list all registries.",
                schema(
                        "registry", "string", "Registry name (e.g. item, block, entity_type, mob_effect, enchantment, menu, attribute, or list_registries)",
                        "modId", "string", "Optional namespace/modId filter (e.g. es_uchiha_madara, photon)",
                        "query", "string", "Optional keyword substring filter",
                        "limit", "integer", "Max entries to return (default 100, max 500)",
                        "offset", "integer", "Pagination offset (default 0)"
                ), true, args -> ModIntrospector.get().queryRegistry(
                        Minecraft.getInstance(),
                        JsonUtil.getString(args, "registry", "list_registries"),
                        JsonUtil.getString(args, "modId", null),
                        JsonUtil.getString(args, "query", null),
                        JsonUtil.getInt(args, "limit", 100),
                        JsonUtil.getInt(args, "offset", 0)
                ));

        reg("list_keybindings", "List all registered KeyMappings (vanilla and EVERY installed mod's custom keybinds).",
                schema(
                        "query", "string", "Optional search filter",
                        "category", "string", "Optional category filter"
                ), true, args -> ModIntrospector.get().listKeybindings(
                        Minecraft.getInstance(),
                        JsonUtil.getString(args, "query", null),
                        JsonUtil.getString(args, "category", null)
                ));

        reg("list_commands", "Inspect live Brigadier command tree (vanilla, server, and mod commands + usages).",
                schema(
                        "prefix", "string", "Optional command name filter",
                        "maxResults", "integer", "Max commands to return (default 120)"
                ), true, args -> ModIntrospector.get().listCommands(
                        Minecraft.getInstance(),
                        JsonUtil.getString(args, "prefix", null),
                        JsonUtil.getInt(args, "maxResults", 120)
                ));

        reg("inspect_class", "Reflect on any loaded Minecraft, NeoForge, or Mod Java class to discover its fields, methods, and constructors for Groovy scripting.",
                schema(
                        "className", "string", "Fully qualified class name",
                        "query", "string", "Optional filter for field/method names"
                ), false, args -> ModIntrospector.get().inspectClass(
                        JsonUtil.getString(args, "className", ""),
                        JsonUtil.getString(args, "query", null)
                ));

        // === Category F: Groovy Code Execution & Persistent Tick Hooks ===
        reg("execute_code", "Execute arbitrary Groovy 4.0 code inside the live Minecraft client! Pre-bound variables: mc, player, level, screen, api, input, nav, actions, perception, mods, registries, state (persistent Map), hooks (register per-tick Groovy closures), config, out.",
                schema(
                        "code", "string", "Groovy script source code to evaluate",
                        "onClientThread", "boolean", "Execute on Minecraft render/client thread (default true)",
                        "timeoutMs", "integer", "Execution timeout in ms (default 25000)"
                ), false, args -> {
                    String code = JsonUtil.getString(args, "code", "");
                    if (code.isBlank()) {
                        JsonObject err = new JsonObject();
                        err.addProperty("ok", false);
                        err.addProperty("error", "code is empty");
                        return err;
                    }
                    long startMs = System.currentTimeMillis();
                    groovy.lang.Script parsed;
                    try {
                        parsed = GroovyEngine.get().parseOffThread(code);
                    } catch (Throwable t) {
                        JsonObject err = new JsonObject();
                        err.addProperty("ok", false);
                        err.addProperty("error", t.toString());
                        err.addProperty("durationMs", System.currentTimeMillis() - startMs);
                        return err;
                    }
                    boolean onMain = JsonUtil.getBoolean(args, "onClientThread", true);
                    Minecraft mc = Minecraft.getInstance();
                    if (!onMain || mc == null || mc.isSameThread()) {
                        return GroovyEngine.get().executeParsed(mc, parsed, startMs);
                    }
                    long timeoutMs = Math.max(3000L, Math.min(60000L, JsonUtil.getLong(args, "timeoutMs", 25000L)));
                    CompletableFuture<JsonObject> fut = new CompletableFuture<>();
                    mc.execute(() -> {
                        try {
                            fut.complete(GroovyEngine.get().executeParsed(mc, parsed, startMs));
                        } catch (Throwable t) {
                            fut.complete(errorJson(t));
                        }
                    });
                    try {
                        return fut.get(timeoutMs, TimeUnit.MILLISECONDS);
                    } catch (Throwable t) {
                        return errorJson(t);
                    }
                });

        reg("manage_hooks", "List, enable, disable, remove, or clear persistent Groovy per-tick hooks registered via execute_code.",
                schema(
                        "action", "string", "list, enable, disable, remove, or clear",
                        "name", "string", "Hook name (for enable/disable/remove)"
                ), false, args -> GroovyEngine.get().manageHooks(
                        JsonUtil.getString(args, "action", "list"),
                        JsonUtil.getString(args, "name", null)
                ));
    }

    public JsonObject buildStatus(Minecraft mc) {
        BotRuntimeConfig cfg = BotRuntimeConfig.get();
        InputController ctrl = InputController.get();

        JsonObject res = new JsonObject();
        res.addProperty("ok", true);
        res.addProperty("botId", cfg.getBotId());
        res.addProperty("host", cfg.getHost());
        res.addProperty("port", cfg.getPort());
        res.addProperty("mode", cfg.getMode());
        res.addProperty("humanPolicy", cfg.getHumanPolicy());
        res.addProperty("humanYieldMs", cfg.getHumanYieldMs());
        res.addProperty("preventMouseGrab", cfg.isPreventMouseGrab());
        res.addProperty("backgroundActive", cfg.isBackgroundActive());
        res.addProperty("humanOverriding", ctrl.isHumanOverriding());
        long idle = ctrl.getHumanIdleMs();
        res.addProperty("humanIdleMs", idle == Long.MAX_VALUE ? -1 : idle);
        res.addProperty("tickCounter", ctrl.getTickCounter());

        if (mc != null) {
            res.addProperty("fps", mc.getFps());
            res.addProperty("windowActive", mc.isWindowActive());
            res.addProperty("inGame", mc.player != null && mc.level != null);
            res.addProperty("screen", mc.screen == null ? null : mc.screen.getClass().getSimpleName());
            if (mc.player != null) {
                res.addProperty("playerName", mc.player.getName().getString());
                res.addProperty("health", JsonUtil.round3(mc.player.getHealth()));
                res.addProperty("food", mc.player.getFoodData().getFoodLevel());
                res.add("pos", JsonUtil.vec3(mc.player.position()));
            }
            if (mc.getCurrentServer() != null) {
                res.addProperty("serverAddress", mc.getCurrentServer().ip);
            }
        }
        return res;
    }
}
