package dev.mcvirtualplayer.perception;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.mojang.brigadier.CommandDispatcher;
import com.mojang.brigadier.tree.CommandNode;
import net.minecraft.client.KeyMapping;
import net.minecraft.client.Minecraft;
import net.minecraft.commands.SharedSuggestionProvider;
import net.minecraft.core.Registry;
import net.minecraft.core.RegistryAccess;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.resources.ResourceKey;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.entity.EntityType;
import net.minecraft.world.item.Item;
import net.minecraft.world.level.block.Block;
import net.neoforged.fml.ModList;
import net.neoforged.neoforgespi.language.IModInfo;

import java.lang.reflect.Constructor;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.lang.reflect.Modifier;
import java.util.*;

public final class ModIntrospector {
    private static final ModIntrospector INSTANCE = new ModIntrospector();

    private ModIntrospector() {}

    public static ModIntrospector get() {
        return INSTANCE;
    }

    public JsonObject listMods(String query) {
        JsonObject res = new JsonObject();
        JsonArray arr = new JsonArray();
        String needle = query == null ? "" : query.trim().toLowerCase(Locale.ROOT);
        for (IModInfo info : ModList.get().getMods()) {
            if (!needle.isEmpty()) {
                String hay = (info.getModId() + " " + info.getDisplayName() + " " + info.getDescription()).toLowerCase(Locale.ROOT);
                if (!hay.contains(needle)) continue;
            }
            JsonObject m = new JsonObject();
            m.addProperty("modId", info.getModId());
            m.addProperty("displayName", info.getDisplayName());
            m.addProperty("version", info.getVersion().toString());
            m.addProperty("namespace", info.getNamespace());
            String desc = info.getDescription();
            if (desc != null && desc.length() > 300) desc = desc.substring(0, 300) + "...";
            m.addProperty("description", desc == null ? "" : desc.trim());
            arr.add(m);
        }
        res.addProperty("ok", true);
        res.addProperty("count", arr.size());
        res.add("mods", arr);
        return res;
    }

    public JsonObject queryRegistry(Minecraft mc, String registryName, String modIdFilter, String query, int limit, int offset) {
        JsonObject res = new JsonObject();
        if (registryName == null || registryName.isBlank() || "list_registries".equalsIgnoreCase(registryName)) {
            JsonArray builtIn = new JsonArray();
            for (ResourceLocation key : BuiltInRegistries.REGISTRY.keySet()) {
                Registry<?> reg = BuiltInRegistries.REGISTRY.get(key);
                JsonObject ro = new JsonObject();
                ro.addProperty("id", key.toString());
                ro.addProperty("size", reg == null ? 0 : reg.size());
                ro.addProperty("source", "builtin");
                builtIn.add(ro);
            }
            JsonArray dynamic = new JsonArray();
            if (mc.level != null) {
                RegistryAccess access = mc.level.registryAccess();
                access.registries().forEach(entry -> {
                    JsonObject ro = new JsonObject();
                    ro.addProperty("id", entry.key().location().toString());
                    ro.addProperty("size", entry.value().size());
                    ro.addProperty("source", "dynamic");
                    dynamic.add(ro);
                });
            }
            res.addProperty("ok", true);
            res.add("builtinRegistries", builtIn);
            res.add("dynamicRegistries", dynamic);
            return res;
        }

        Registry<?> target = resolveRegistry(mc, registryName.trim());
        if (target == null) {
            res.addProperty("ok", false);
            res.addProperty("error", "Registry not found: " + registryName + " (use 'list_registries' to inspect all)");
            return res;
        }

        String modNeedle = modIdFilter == null ? "" : modIdFilter.trim().toLowerCase(Locale.ROOT);
        String qNeedle = query == null ? "" : query.trim().toLowerCase(Locale.ROOT);
        int lim = Math.max(1, Math.min(500, limit));
        int off = Math.max(0, offset);

        List<ResourceLocation> matched = new ArrayList<>();
        for (ResourceLocation key : target.keySet()) {
            if (!modNeedle.isEmpty() && !key.getNamespace().toLowerCase(Locale.ROOT).equals(modNeedle)) {
                continue;
            }
            if (!qNeedle.isEmpty() && !key.toString().toLowerCase(Locale.ROOT).contains(qNeedle)) {
                continue;
            }
            matched.add(key);
        }
        matched.sort(Comparator.comparing(ResourceLocation::toString));

        JsonArray items = new JsonArray();
        int end = Math.min(matched.size(), off + lim);
        for (int i = off; i < end; i++) {
            ResourceLocation key = matched.get(i);
            Object val = target.get(key);
            JsonObject o = new JsonObject();
            o.addProperty("id", key.toString());
            o.addProperty("namespace", key.getNamespace());
            o.addProperty("path", key.getPath());
            if (val != null) {
                o.addProperty("class", val.getClass().getName());
                if (val instanceof Item item) {
                    o.addProperty("displayName", item.getDescription().getString());
                } else if (val instanceof Block block) {
                    o.addProperty("displayName", block.getName().getString());
                } else if (val instanceof EntityType<?> et) {
                    o.addProperty("displayName", et.getDescription().getString());
                }
            }
            items.add(o);
        }

        res.addProperty("ok", true);
        res.addProperty("registry", target.key().location().toString());
        res.addProperty("totalRegistrySize", target.size());
        res.addProperty("totalMatched", matched.size());
        res.addProperty("offset", off);
        res.addProperty("limit", lim);
        res.add("entries", items);
        return res;
    }

    private Registry<?> resolveRegistry(Minecraft mc, String name) {
        String normalized = name.contains(":") ? name : "minecraft:" + name;
        ResourceLocation rl = ResourceLocation.tryParse(normalized);
        if (rl != null) {
            Registry<?> built = BuiltInRegistries.REGISTRY.get(rl);
            if (built != null) return built;
            if (mc.level != null) {
                ResourceKey<Registry<Object>> key = ResourceKey.createRegistryKey(rl);
                Optional<Registry<Object>> dyn = mc.level.registryAccess().registry(key);
                if (dyn.isPresent()) return dyn.get();
            }
        }
        // Fallback suffix match
        String lower = name.toLowerCase(Locale.ROOT);
        for (ResourceLocation k : BuiltInRegistries.REGISTRY.keySet()) {
            if (k.getPath().equalsIgnoreCase(lower) || k.toString().toLowerCase(Locale.ROOT).contains(lower)) {
                return BuiltInRegistries.REGISTRY.get(k);
            }
        }
        if (mc.level != null) {
            for (var entry : mc.level.registryAccess().registries().toList()) {
                ResourceLocation k = entry.key().location();
                if (k.getPath().equalsIgnoreCase(lower) || k.toString().toLowerCase(Locale.ROOT).contains(lower)) {
                    return entry.value();
                }
            }
        }
        return null;
    }

    public JsonObject listKeybindings(Minecraft mc, String query, String categoryFilter) {
        JsonObject res = new JsonObject();
        JsonArray arr = new JsonArray();
        String q = query == null ? "" : query.trim().toLowerCase(Locale.ROOT);
        String cat = categoryFilter == null ? "" : categoryFilter.trim().toLowerCase(Locale.ROOT);

        for (KeyMapping km : mc.options.keyMappings) {
            if (!cat.isEmpty() && !km.getCategory().toLowerCase(Locale.ROOT).contains(cat)) {
                continue;
            }
            String hay = (km.getName() + " " + km.getCategory() + " " + km.getTranslatedKeyMessage().getString()).toLowerCase(Locale.ROOT);
            if (!q.isEmpty() && !hay.contains(q)) {
                continue;
            }
            JsonObject ko = new JsonObject();
            ko.addProperty("name", km.getName());
            ko.addProperty("category", km.getCategory());
            ko.addProperty("boundKey", km.getTranslatedKeyMessage().getString());
            ko.addProperty("keyCode", km.saveString());
            ko.addProperty("defaultKey", km.getDefaultKey().getName());
            ko.addProperty("isDown", km.isDown());
            ko.addProperty("isVanilla", km.getCategory().startsWith("key.categories."));
            arr.add(ko);
        }
        res.addProperty("ok", true);
        res.addProperty("count", arr.size());
        res.add("keybindings", arr);
        return res;
    }

    public JsonObject listCommands(Minecraft mc, String prefix, int maxResults) {
        JsonObject res = new JsonObject();
        if (mc.player == null || mc.player.connection == null) {
            res.addProperty("ok", false);
            res.addProperty("error", "Not connected to a world/server");
            return res;
        }
        CommandDispatcher<SharedSuggestionProvider> dispatcher = mc.player.connection.getCommands();
        String filter = prefix == null ? "" : prefix.trim().toLowerCase(Locale.ROOT);
        if (filter.startsWith("/")) filter = filter.substring(1);

        int limit = Math.max(1, Math.min(300, maxResults));
        JsonArray cmds = new JsonArray();
        for (CommandNode<SharedSuggestionProvider> child : dispatcher.getRoot().getChildren()) {
            String name = child.getName();
            if (!filter.isEmpty() && !name.toLowerCase(Locale.ROOT).contains(filter)) continue;
            JsonObject co = new JsonObject();
            co.addProperty("name", "/" + name);
            Map<CommandNode<SharedSuggestionProvider>, String> usage = dispatcher.getSmartUsage(child, mc.player.connection.getSuggestionsProvider());
            JsonArray subs = new JsonArray();
            int subCount = 0;
            for (String u : usage.values()) {
                if (subCount++ >= 25) break;
                subs.add("/" + name + " " + u);
            }
            co.add("usages", subs);
            cmds.add(co);
            if (cmds.size() >= limit) break;
        }
        res.addProperty("ok", true);
        res.addProperty("count", cmds.size());
        res.add("commands", cmds);
        return res;
    }

    public JsonObject inspectClass(String className, String query) {
        JsonObject res = new JsonObject();
        if (className == null || className.isBlank()) {
            res.addProperty("ok", false);
            res.addProperty("error", "className is required");
            return res;
        }
        try {
            ClassLoader cl = ModIntrospector.class.getClassLoader();
            Class<?> cls = Class.forName(className.trim(), false, cl);
            String needle = query == null ? "" : query.trim().toLowerCase(Locale.ROOT);

            res.addProperty("ok", true);
            res.addProperty("name", cls.getName());
            res.addProperty("modifiers", Modifier.toString(cls.getModifiers()));
            if (cls.getSuperclass() != null) {
                res.addProperty("superclass", cls.getSuperclass().getName());
            }
            JsonArray ifaces = new JsonArray();
            for (Class<?> iface : cls.getInterfaces()) ifaces.add(iface.getName());
            res.add("interfaces", ifaces);

            JsonArray ctors = new JsonArray();
            for (Constructor<?> c : cls.getDeclaredConstructors()) {
                if (ctors.size() >= 40) break;
                ctors.add(c.toString());
            }
            res.add("constructors", ctors);

            JsonArray fields = new JsonArray();
            for (Field f : cls.getDeclaredFields()) {
                if (!needle.isEmpty() && !f.getName().toLowerCase(Locale.ROOT).contains(needle)) continue;
                if (fields.size() >= 120) break;
                JsonObject fo = new JsonObject();
                fo.addProperty("name", f.getName());
                fo.addProperty("type", f.getType().getSimpleName());
                fo.addProperty("modifiers", Modifier.toString(f.getModifiers()));
                fields.add(fo);
            }
            res.add("fields", fields);

            JsonArray methods = new JsonArray();
            for (Method m : cls.getDeclaredMethods()) {
                if (!needle.isEmpty() && !m.getName().toLowerCase(Locale.ROOT).contains(needle)) continue;
                if (methods.size() >= 150) break;
                StringBuilder sig = new StringBuilder();
                sig.append(Modifier.toString(m.getModifiers())).append(" ")
                        .append(m.getReturnType().getSimpleName()).append(" ")
                        .append(m.getName()).append("(");
                Class<?>[] params = m.getParameterTypes();
                for (int i = 0; i < params.length; i++) {
                    if (i > 0) sig.append(", ");
                    sig.append(params[i].getSimpleName());
                }
                sig.append(")");
                methods.add(sig.toString());
            }
            res.add("methods", methods);
            return res;
        } catch (Throwable t) {
            res.addProperty("ok", false);
            res.addProperty("error", t.toString());
            return res;
        }
    }
}
