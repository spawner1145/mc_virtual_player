package dev.mcvirtualplayer.script;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import dev.mcvirtualplayer.bridge.JsonUtil;
import dev.mcvirtualplayer.config.BotRuntimeConfig;
import dev.mcvirtualplayer.control.ActionExecutor;
import dev.mcvirtualplayer.control.InputController;
import dev.mcvirtualplayer.control.PathNavigator;
import dev.mcvirtualplayer.perception.ModIntrospector;
import dev.mcvirtualplayer.perception.WorldPerception;
import groovy.lang.Binding;
import groovy.lang.Closure;
import groovy.lang.GroovyShell;
import net.minecraft.client.Minecraft;
import net.minecraft.core.registries.BuiltInRegistries;
import org.codehaus.groovy.control.CompilerConfiguration;

import java.io.PrintWriter;
import java.io.StringWriter;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;

public final class GroovyEngine {
    private static final GroovyEngine INSTANCE = new GroovyEngine();

    public static final class TickHook {
        public final String name;
        public final Closure<?> closure;
        public final int intervalTicks;
        public volatile boolean enabled = true;
        public volatile int errorCount = 0;
        public volatile String lastError = null;
        public volatile long invocations = 0;

        public TickHook(String name, Closure<?> closure, int intervalTicks) {
            this.name = name;
            this.closure = closure;
            this.intervalTicks = Math.max(1, intervalTicks);
        }
    }

    public final class HookManager {
        public String add(String name, Closure<?> closure) {
            return add(name, 1, closure);
        }

        public String add(String name, int intervalTicks, Closure<?> closure) {
            if (name == null || name.isBlank() || closure == null) {
                throw new IllegalArgumentException("name and closure are required");
            }
            tickHooks.put(name, new TickHook(name, closure, intervalTicks));
            return "Registered hook: " + name + " (every " + Math.max(1, intervalTicks) + " ticks)";
        }

        public boolean remove(String name) {
            return tickHooks.remove(name) != null;
        }

        public void clear() {
            tickHooks.clear();
        }

        public java.util.Set<String> names() {
            return tickHooks.keySet();
        }
    }

    public static final class ScriptApi {
        private final Minecraft mc;

        public ScriptApi(Minecraft mc) {
            this.mc = mc;
        }

        public JsonObject chat(String msg) { return ActionExecutor.get().sendChat(mc, msg); }
        public JsonObject cmd(String command) {
            String c = command.startsWith("/") ? command : "/" + command;
            return ActionExecutor.get().sendChat(mc, c);
        }
        public void move(double forward, double strafe, boolean jump, boolean sneak, boolean sprint, int ticks) {
            InputController.get().setMovement((float) forward, (float) strafe, jump, sneak, sprint, ticks);
        }
        public void stop() { InputController.get().stopAll(); }
        public void nav(double x, double y, double z) { PathNavigator.get().navigateTo(x, y, z, 1.5, true, 400); }
        public void nav(double x, double y, double z, double range, boolean sprint, int timeoutTicks) {
            PathNavigator.get().navigateTo(x, y, z, range, sprint, timeoutTicks);
        }
        public void follow(int entityId) { PathNavigator.get().followEntity(entityId, 2.0, true, 400); }
        public JsonObject lookAt(double x, double y, double z) { return ActionExecutor.get().lookAt(mc, x, y, z, null, null, null, 360f); }
        public JsonObject lookAtEntity(int entityId) { return ActionExecutor.get().lookAt(mc, null, null, null, entityId, null, null, 360f); }
        public JsonObject attack(Integer entityId) { return ActionExecutor.get().attack(mc, entityId, true); }
        public JsonObject useItem() { return ActionExecutor.get().useItem(mc, "MAIN_HAND", 1); }
        public JsonObject useItem(String hand, int holdTicks) { return ActionExecutor.get().useItem(mc, hand, holdTicks); }
        public JsonObject mine(int x, int y, int z) { return ActionExecutor.get().mineBlock(mc, x, y, z, "up", 200); }
        public JsonObject place(int x, int y, int z, String face) { return ActionExecutor.get().placeOrInteractBlock(mc, x, y, z, face, "MAIN_HAND", null, null); }
        public JsonObject selectSlot(int slot) { return ActionExecutor.get().selectHotbar(mc, slot, null); }
        public JsonObject selectItem(String itemId) { return ActionExecutor.get().selectHotbar(mc, null, itemId); }
        public JsonObject clickSlot(int slotIndex, int button, String clickType) { return ActionExecutor.get().inventoryClick(mc, slotIndex, button, clickType); }
        public JsonObject pressKey(String keyName) { return ActionExecutor.get().triggerKeybind(mc, keyName, "click", 1); }
        public JsonObject holdKey(String keyName, int ticks) { return ActionExecutor.get().triggerKeybind(mc, keyName, "hold", ticks); }
        public JsonObject releaseKey(String keyName) { return ActionExecutor.get().triggerKeybind(mc, keyName, "release", 0); }
        public JsonObject connect(String address) { return ActionExecutor.get().connectServer(mc, address, address); }
        public JsonObject disconnect() { return ActionExecutor.get().disconnect(mc); }
        public JsonObject playerState() { return WorldPerception.get().getPlayerState(mc); }
        public JsonObject inventory() { return WorldPerception.get().getInventory(mc); }
        public JsonObject entities(double radius) { return WorldPerception.get().getNearbyEntities(mc, radius, null, null, false, false, 64); }
        public JsonObject scanBlocks(int radius, String query) { return WorldPerception.get().scanBlocks(mc, radius, query, null, 64); }
        public JsonObject mods() { return ModIntrospector.get().listMods(null); }
        public JsonObject registry(String name, String modId, String query) { return ModIntrospector.get().queryRegistry(mc, name, modId, query, 100, 0); }
        public JsonObject keybindings(String query) { return ModIntrospector.get().listKeybindings(mc, query, null); }
        public JsonObject inspectClass(String className) { return ModIntrospector.get().inspectClass(className, null); }
    }

    private final Map<String, Object> sharedState = new ConcurrentHashMap<>();
    private final Map<String, TickHook> tickHooks = new ConcurrentHashMap<>();
    private final HookManager hookManager = new HookManager();
    private volatile boolean warmedUp = false;

    private GroovyEngine() {}

    public static GroovyEngine get() {
        return INSTANCE;
    }

    public void warmupAsync() {
        if (warmedUp) return;
        warmedUp = true;
        Thread t = new Thread(() -> {
            ClassLoader prev = Thread.currentThread().getContextClassLoader();
            try {
                ClassLoader modCl = GroovyEngine.class.getClassLoader();
                Thread.currentThread().setContextClassLoader(modCl);
                new GroovyShell(modCl).evaluate("1 + 1");
            } catch (Throwable ignored) {
            } finally {
                Thread.currentThread().setContextClassLoader(prev);
            }
        }, "mcvp-groovy-warmup");
        t.setDaemon(true);
        t.start();
    }

    public groovy.lang.Script parseOffThread(String code) {
        ClassLoader prevCl = Thread.currentThread().getContextClassLoader();
        ClassLoader modCl = GroovyEngine.class.getClassLoader();
        try {
            Thread.currentThread().setContextClassLoader(modCl);
            GroovyShell shell = new GroovyShell(modCl, new Binding(), new CompilerConfiguration());
            return shell.parse(code);
        } finally {
            Thread.currentThread().setContextClassLoader(prevCl);
        }
    }

    public JsonObject executeParsed(Minecraft mc, groovy.lang.Script script, long startMs) {
        JsonObject res = new JsonObject();
        StringWriter stdoutBuf = new StringWriter();
        PrintWriter out = new PrintWriter(stdoutBuf, true);

        ClassLoader prevCl = Thread.currentThread().getContextClassLoader();
        ClassLoader modCl = GroovyEngine.class.getClassLoader();
        try {
            Thread.currentThread().setContextClassLoader(modCl);
            Binding binding = new Binding();
            binding.setVariable("mc", mc);
            binding.setVariable("player", mc.player);
            binding.setVariable("level", mc.level);
            binding.setVariable("screen", mc.screen);
            binding.setVariable("config", BotRuntimeConfig.get());
            binding.setVariable("input", InputController.get());
            binding.setVariable("nav", PathNavigator.get());
            binding.setVariable("actions", ActionExecutor.get());
            binding.setVariable("perception", WorldPerception.get());
            binding.setVariable("mods", ModIntrospector.get());
            binding.setVariable("registries", BuiltInRegistries.REGISTRY);
            binding.setVariable("api", new ScriptApi(mc));
            binding.setVariable("state", sharedState);
            binding.setVariable("hooks", hookManager);
            binding.setVariable("out", out);

            script.setBinding(binding);
            Object result = script.run();
            out.flush();

            res.addProperty("ok", true);
            res.add("result", JsonUtil.toJsonSafe(result));
            res.addProperty("resultType", result == null ? "null" : result.getClass().getName());
            res.addProperty("stdout", stdoutBuf.toString());
            res.addProperty("durationMs", System.currentTimeMillis() - startMs);
            return res;
        } catch (Throwable t) {
            out.flush();
            StringWriter sw = new StringWriter();
            t.printStackTrace(new PrintWriter(sw));
            String trace = sw.toString();
            if (trace.length() > 4000) trace = trace.substring(0, 4000) + "...";

            res.addProperty("ok", false);
            res.addProperty("error", t.toString());
            res.addProperty("stackTrace", trace);
            res.addProperty("stdout", stdoutBuf.toString());
            res.addProperty("durationMs", System.currentTimeMillis() - startMs);
            return res;
        } finally {
            Thread.currentThread().setContextClassLoader(prevCl);
        }
    }

    public JsonObject execute(Minecraft mc, String code) {
        if (code == null || code.isBlank()) {
            JsonObject res = new JsonObject();
            res.addProperty("ok", false);
            res.addProperty("error", "code is empty");
            return res;
        }
        long start = System.currentTimeMillis();
        try {
            groovy.lang.Script script = parseOffThread(code);
            return executeParsed(mc, script, start);
        } catch (Throwable t) {
            JsonObject res = new JsonObject();
            StringWriter sw = new StringWriter();
            t.printStackTrace(new PrintWriter(sw));
            res.addProperty("ok", false);
            res.addProperty("error", t.toString());
            res.addProperty("stackTrace", sw.toString().substring(0, Math.min(4000, sw.toString().length())));
            res.addProperty("durationMs", System.currentTimeMillis() - start);
            return res;
        }
    }

    public void onClientTick(Minecraft mc, int tickCounter) {
        if (tickHooks.isEmpty() || mc.player == null) return;
        ScriptApi api = new ScriptApi(mc);
        for (TickHook hook : tickHooks.values()) {
            if (!hook.enabled) continue;
            if (tickCounter % hook.intervalTicks != 0) continue;
            try {
                hook.invocations++;
                int params = hook.closure.getMaximumNumberOfParameters();
                if (params == 0) {
                    hook.closure.call();
                } else if (params == 1) {
                    hook.closure.call(api);
                } else if (params == 2) {
                    hook.closure.call(mc, mc.player);
                } else {
                    hook.closure.call(mc, mc.player, api);
                }
                hook.errorCount = 0;
            } catch (Throwable t) {
                hook.errorCount++;
                hook.lastError = t.toString();
                if (hook.errorCount >= 5) {
                    hook.enabled = false;
                }
            }
        }
    }

    public JsonObject manageHooks(String action, String name) {
        JsonObject res = new JsonObject();
        String act = action == null ? "list" : action.toLowerCase();
        switch (act) {
            case "remove" -> {
                boolean removed = name != null && tickHooks.remove(name) != null;
                res.addProperty("ok", true);
                res.addProperty("removed", removed);
            }
            case "enable" -> {
                TickHook h = name == null ? null : tickHooks.get(name);
                if (h != null) {
                    h.enabled = true;
                    h.errorCount = 0;
                }
                res.addProperty("ok", h != null);
            }
            case "disable" -> {
                TickHook h = name == null ? null : tickHooks.get(name);
                if (h != null) h.enabled = false;
                res.addProperty("ok", h != null);
            }
            case "clear" -> {
                tickHooks.clear();
                res.addProperty("ok", true);
            }
            default -> {
                res.addProperty("ok", true);
            }
        }
        JsonArray arr = new JsonArray();
        for (TickHook h : tickHooks.values()) {
            JsonObject ho = new JsonObject();
            ho.addProperty("name", h.name);
            ho.addProperty("intervalTicks", h.intervalTicks);
            ho.addProperty("enabled", h.enabled);
            ho.addProperty("invocations", h.invocations);
            ho.addProperty("errorCount", h.errorCount);
            if (h.lastError != null) ho.addProperty("lastError", h.lastError);
            arr.add(ho);
        }
        res.add("hooks", arr);
        return res;
    }
}
