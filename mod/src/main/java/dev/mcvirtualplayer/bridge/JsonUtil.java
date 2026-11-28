package dev.mcvirtualplayer.bridge;

import com.google.gson.*;
import net.minecraft.core.BlockPos;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.nbt.*;
import net.minecraft.network.chat.Component;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.entity.LivingEntity;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.block.state.properties.Property;
import net.minecraft.world.phys.Vec3;

import java.lang.reflect.Array;
import java.util.*;

public final class JsonUtil {
    public static final Gson GSON = new GsonBuilder()
            .serializeNulls()
            .disableHtmlEscaping()
            .create();

    public static final Gson PRETTY_GSON = new GsonBuilder()
            .setPrettyPrinting()
            .serializeNulls()
            .disableHtmlEscaping()
            .create();

    private JsonUtil() {}

    public static JsonObject vec3(Vec3 v) {
        JsonObject o = new JsonObject();
        o.addProperty("x", round3(v.x));
        o.addProperty("y", round3(v.y));
        o.addProperty("z", round3(v.z));
        return o;
    }

    public static JsonObject blockPos(BlockPos pos) {
        JsonObject o = new JsonObject();
        o.addProperty("x", pos.getX());
        o.addProperty("y", pos.getY());
        o.addProperty("z", pos.getZ());
        return o;
    }

    public static JsonObject itemStack(ItemStack stack, int slot) {
        JsonObject o = new JsonObject();
        if (slot >= 0) o.addProperty("slot", slot);
        if (stack == null || stack.isEmpty()) {
            o.addProperty("empty", true);
            o.addProperty("id", "minecraft:air");
            o.addProperty("count", 0);
            return o;
        }
        ResourceLocation id = BuiltInRegistries.ITEM.getKey(stack.getItem());
        o.addProperty("empty", false);
        o.addProperty("id", id.toString());
        o.addProperty("name", stack.getHoverName().getString());
        o.addProperty("count", stack.getCount());
        o.addProperty("maxStackSize", stack.getMaxStackSize());
        if (stack.isDamageableItem()) {
            o.addProperty("damage", stack.getDamageValue());
            o.addProperty("maxDamage", stack.getMaxDamage());
        }
        if (!stack.getComponentsPatch().isEmpty()) {
            o.addProperty("componentsPatch", stack.getComponentsPatch().toString());
        }
        return o;
    }

    public static JsonObject blockState(BlockState state) {
        JsonObject o = new JsonObject();
        ResourceLocation id = BuiltInRegistries.BLOCK.getKey(state.getBlock());
        o.addProperty("id", id.toString());
        o.addProperty("name", state.getBlock().getName().getString());
        o.addProperty("isAir", state.isAir());
        o.addProperty("solid", state.blocksMotion());
        o.addProperty("liquid", !state.getFluidState().isEmpty());
        JsonObject props = new JsonObject();
        for (Property<?> prop : state.getProperties()) {
            props.addProperty(prop.getName(), String.valueOf(state.getValue(prop)));
        }
        o.add("properties", props);
        return o;
    }

    public static JsonElement tagToJson(Tag tag) {
        if (tag == null) return JsonNull.INSTANCE;
        if (tag instanceof CompoundTag ct) {
            JsonObject obj = new JsonObject();
            for (String key : ct.getAllKeys()) {
                obj.add(key, tagToJson(ct.get(key)));
            }
            return obj;
        }
        if (tag instanceof CollectionTag<?> list) {
            JsonArray arr = new JsonArray();
            int max = Math.min(list.size(), 128);
            for (int i = 0; i < max; i++) {
                arr.add(tagToJson(list.get(i)));
            }
            return arr;
        }
        if (tag instanceof NumericTag num) {
            if (tag instanceof DoubleTag || tag instanceof FloatTag) {
                return new JsonPrimitive(num.getAsDouble());
            }
            return new JsonPrimitive(num.getAsLong());
        }
        if (tag instanceof StringTag st) {
            return new JsonPrimitive(st.getAsString());
        }
        return new JsonPrimitive(tag.getAsString());
    }

    public static JsonElement toJsonSafe(Object obj) {
        return toJsonSafe(obj, 0, new IdentityHashMap<>());
    }

    private static JsonElement toJsonSafe(Object obj, int depth, IdentityHashMap<Object, Boolean> seen) {
        if (obj == null) return JsonNull.INSTANCE;
        if (obj instanceof JsonElement je) return je;
        if (obj instanceof Boolean b) return new JsonPrimitive(b);
        if (obj instanceof Number n) {
            double d = n.doubleValue();
            if (Double.isNaN(d) || Double.isInfinite(d)) return new JsonPrimitive(String.valueOf(n));
            return new JsonPrimitive(n);
        }
        if (obj instanceof Character c) return new JsonPrimitive(c);
        if (obj instanceof CharSequence s) return new JsonPrimitive(s.toString());
        if (obj instanceof Enum<?> e) return new JsonPrimitive(e.name());
        if (obj instanceof ResourceLocation rl) return new JsonPrimitive(rl.toString());
        if (obj instanceof Component comp) return new JsonPrimitive(comp.getString());
        if (obj instanceof Vec3 v) return vec3(v);
        if (obj instanceof BlockPos bp) return blockPos(bp);
        if (obj instanceof ItemStack is) return itemStack(is, -1);
        if (obj instanceof BlockState bs) return blockState(bs);
        if (obj instanceof Tag tag) return tagToJson(tag);
        if (obj instanceof Entity entity) {
            JsonObject o = new JsonObject();
            o.addProperty("id", entity.getId());
            o.addProperty("uuid", entity.getStringUUID());
            o.addProperty("type", BuiltInRegistries.ENTITY_TYPE.getKey(entity.getType()).toString());
            o.addProperty("name", entity.getName().getString());
            o.add("pos", vec3(entity.position()));
            if (entity instanceof LivingEntity le) {
                o.addProperty("health", round3(le.getHealth()));
                o.addProperty("maxHealth", round3(le.getMaxHealth()));
            }
            return o;
        }

        if (depth > 5 || seen.containsKey(obj)) {
            return new JsonPrimitive(String.valueOf(obj));
        }
        seen.put(obj, Boolean.TRUE);
        try {
            if (obj instanceof Map<?, ?> map) {
                JsonObject o = new JsonObject();
                int count = 0;
                for (Map.Entry<?, ?> entry : map.entrySet()) {
                    if (count++ >= 200) {
                        o.addProperty("_truncated", map.size() - 200);
                        break;
                    }
                    o.add(String.valueOf(entry.getKey()), toJsonSafe(entry.getValue(), depth + 1, seen));
                }
                return o;
            }
            if (obj instanceof Iterable<?> it) {
                JsonArray arr = new JsonArray();
                int count = 0;
                for (Object item : it) {
                    if (count++ >= 200) break;
                    arr.add(toJsonSafe(item, depth + 1, seen));
                }
                return arr;
            }
            if (obj.getClass().isArray()) {
                JsonArray arr = new JsonArray();
                int len = Math.min(Array.getLength(obj), 200);
                for (int i = 0; i < len; i++) {
                    arr.add(toJsonSafe(Array.get(obj, i), depth + 1, seen));
                }
                return arr;
            }
            return new JsonPrimitive(String.valueOf(obj));
        } finally {
            seen.remove(obj);
        }
    }

    public static double round3(double v) {
        return Math.round(v * 1000.0) / 1000.0;
    }

    public static String getString(JsonObject obj, String key, String fallback) {
        if (obj == null || !obj.has(key) || obj.get(key).isJsonNull()) return fallback;
        try {
            return obj.get(key).getAsString();
        } catch (Exception e) {
            return fallback;
        }
    }

    public static int getInt(JsonObject obj, String key, int fallback) {
        if (obj == null || !obj.has(key) || obj.get(key).isJsonNull()) return fallback;
        try {
            return obj.get(key).getAsInt();
        } catch (Exception e) {
            return fallback;
        }
    }

    public static long getLong(JsonObject obj, String key, long fallback) {
        if (obj == null || !obj.has(key) || obj.get(key).isJsonNull()) return fallback;
        try {
            return obj.get(key).getAsLong();
        } catch (Exception e) {
            return fallback;
        }
    }

    public static double getDouble(JsonObject obj, String key, double fallback) {
        if (obj == null || !obj.has(key) || obj.get(key).isJsonNull()) return fallback;
        try {
            return obj.get(key).getAsDouble();
        } catch (Exception e) {
            return fallback;
        }
    }

    public static boolean getBoolean(JsonObject obj, String key, boolean fallback) {
        if (obj == null || !obj.has(key) || obj.get(key).isJsonNull()) return fallback;
        try {
            return obj.get(key).getAsBoolean();
        } catch (Exception e) {
            return fallback;
        }
    }
}
