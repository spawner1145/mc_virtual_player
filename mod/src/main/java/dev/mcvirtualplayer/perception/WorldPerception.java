package dev.mcvirtualplayer.perception;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import dev.mcvirtualplayer.bridge.JsonUtil;
import net.minecraft.client.Minecraft;
import net.minecraft.client.gui.components.AbstractWidget;
import net.minecraft.client.gui.components.events.GuiEventListener;
import net.minecraft.client.gui.screens.Screen;
import net.minecraft.client.gui.screens.inventory.AbstractContainerScreen;
import net.minecraft.client.multiplayer.ClientLevel;
import net.minecraft.client.multiplayer.PlayerInfo;
import net.minecraft.client.player.LocalPlayer;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Holder;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.nbt.CompoundTag;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.effect.MobEffectInstance;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.entity.LivingEntity;
import net.minecraft.world.entity.ai.attributes.Attribute;
import net.minecraft.world.entity.ai.attributes.AttributeInstance;
import net.minecraft.world.entity.monster.Enemy;
import net.minecraft.world.entity.player.Inventory;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.inventory.AbstractContainerMenu;
import net.minecraft.world.inventory.Slot;
import net.minecraft.world.level.biome.Biome;
import net.minecraft.world.level.block.entity.BlockEntity;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.phys.AABB;
import net.minecraft.world.phys.BlockHitResult;
import net.minecraft.world.phys.EntityHitResult;
import net.minecraft.world.phys.HitResult;
import net.minecraft.world.phys.Vec3;

import java.util.*;
import java.util.concurrent.ConcurrentLinkedDeque;
import java.util.concurrent.atomic.AtomicLong;

public final class WorldPerception {
    private static final WorldPerception INSTANCE = new WorldPerception();
    private static final int MAX_CHAT_HISTORY = 250;

    public record ChatEntry(long id, long timestampMs, String source, String message) {}

    private final Deque<ChatEntry> chatHistory = new ConcurrentLinkedDeque<>();
    private final AtomicLong chatSeq = new AtomicLong(0);

    private WorldPerception() {}

    public static WorldPerception get() {
        return INSTANCE;
    }

    public void recordChat(String source, String message) {
        if (message == null || message.isBlank()) return;
        chatHistory.addLast(new ChatEntry(chatSeq.incrementAndGet(), System.currentTimeMillis(), source, message));
        while (chatHistory.size() > MAX_CHAT_HISTORY) {
            chatHistory.pollFirst();
        }
    }

    public JsonObject getChatHistory(int limit, long sinceId) {
        JsonObject res = new JsonObject();
        JsonArray arr = new JsonArray();
        List<ChatEntry> all = new ArrayList<>(chatHistory);
        int lim = Math.max(1, Math.min(200, limit));
        int start = Math.max(0, all.size() - lim);
        long latestId = chatSeq.get();
        for (int i = start; i < all.size(); i++) {
            ChatEntry e = all.get(i);
            if (e.id() <= sinceId) continue;
            JsonObject o = new JsonObject();
            o.addProperty("id", e.id());
            o.addProperty("timestampMs", e.timestampMs());
            o.addProperty("source", e.source());
            o.addProperty("message", e.message());
            arr.add(o);
        }
        res.addProperty("ok", true);
        res.addProperty("latestId", latestId);
        res.add("messages", arr);
        return res;
    }

    public JsonObject getPlayerState(Minecraft mc) {
        JsonObject res = new JsonObject();
        LocalPlayer p = mc.player;
        ClientLevel level = mc.level;
        if (p == null || level == null) {
            res.addProperty("ok", true);
            res.addProperty("inGame", false);
            return res;
        }
        res.addProperty("ok", true);
        res.addProperty("inGame", true);
        res.addProperty("name", p.getName().getString());
        res.addProperty("uuid", p.getStringUUID());
        res.addProperty("entityId", p.getId());
        res.add("pos", JsonUtil.vec3(p.position()));
        res.add("blockPos", JsonUtil.blockPos(p.blockPosition()));
        res.add("velocity", JsonUtil.vec3(p.getDeltaMovement()));
        res.addProperty("yaw", JsonUtil.round3(p.getYRot()));
        res.addProperty("pitch", JsonUtil.round3(p.getXRot()));
        res.addProperty("health", JsonUtil.round3(p.getHealth()));
        res.addProperty("maxHealth", JsonUtil.round3(p.getMaxHealth()));
        res.addProperty("absorption", JsonUtil.round3(p.getAbsorptionAmount()));
        res.addProperty("food", p.getFoodData().getFoodLevel());
        res.addProperty("saturation", JsonUtil.round3(p.getFoodData().getSaturationLevel()));
        res.addProperty("air", p.getAirSupply());
        res.addProperty("maxAir", p.getMaxAirSupply());
        res.addProperty("xpLevel", p.experienceLevel);
        res.addProperty("xpProgress", JsonUtil.round3(p.experienceProgress));
        res.addProperty("isAlive", p.isAlive());
        res.addProperty("onGround", p.onGround());
        res.addProperty("inWater", p.isInWater());
        res.addProperty("inLava", p.isInLava());
        res.addProperty("isSprinting", p.isSprinting());
        res.addProperty("isCrouching", p.isCrouching());
        res.addProperty("isSwimming", p.isSwimming());
        res.addProperty("isFlying", p.getAbilities().flying);
        res.addProperty("mayFly", p.getAbilities().mayfly);
        res.addProperty("isUsingItem", p.isUsingItem());
        res.addProperty("useItemRemainingTicks", p.getUseItemRemainingTicks());
        res.addProperty("attackStrengthScale", JsonUtil.round3(p.getAttackStrengthScale(0f)));
        res.addProperty("selectedSlot", p.getInventory().selected);
        res.add("mainHand", JsonUtil.itemStack(p.getMainHandItem(), p.getInventory().selected));
        res.add("offHand", JsonUtil.itemStack(p.getOffhandItem(), 40));

        if (mc.gameMode != null && mc.gameMode.getPlayerMode() != null) {
            res.addProperty("gameMode", mc.gameMode.getPlayerMode().getName());
        }
        res.addProperty("dimension", level.dimension().location().toString());
        Holder<Biome> biomeHolder = level.getBiome(p.blockPosition());
        biomeHolder.unwrapKey().ifPresent(k -> res.addProperty("biome", k.location().toString()));

        if (p.getVehicle() != null) {
            JsonObject veh = new JsonObject();
            veh.addProperty("id", p.getVehicle().getId());
            veh.addProperty("type", BuiltInRegistries.ENTITY_TYPE.getKey(p.getVehicle().getType()).toString());
            veh.addProperty("name", p.getVehicle().getName().getString());
            res.add("vehicle", veh);
        }

        // Active potion/mod effects
        JsonArray effects = new JsonArray();
        for (MobEffectInstance eff : p.getActiveEffects()) {
            JsonObject eo = new JsonObject();
            eff.getEffect().unwrapKey().ifPresent(k -> eo.addProperty("id", k.location().toString()));
            eo.addProperty("amplifier", eff.getAmplifier());
            eo.addProperty("durationTicks", eff.getDuration());
            effects.add(eo);
        }
        res.add("effects", effects);

        // Attributes (includes vanilla + ALL mod-registered attributes!)
        JsonObject attrs = new JsonObject();
        for (Holder.Reference<Attribute> attrHolder : BuiltInRegistries.ATTRIBUTE.holders().toList()) {
            AttributeInstance inst = p.getAttribute(attrHolder);
            if (inst != null) {
                attrs.addProperty(attrHolder.key().location().toString(), JsonUtil.round3(inst.getValue()));
            }
        }
        res.add("attributes", attrs);

        // Crosshair hit target
        HitResult hit = mc.hitResult;
        if (hit != null) {
            JsonObject ho = new JsonObject();
            ho.addProperty("type", hit.getType().name());
            ho.add("location", JsonUtil.vec3(hit.getLocation()));
            if (hit instanceof BlockHitResult bhr) {
                ho.add("blockPos", JsonUtil.blockPos(bhr.getBlockPos()));
                ho.addProperty("face", bhr.getDirection().getName());
                ho.add("block", JsonUtil.blockState(level.getBlockState(bhr.getBlockPos())));
            } else if (hit instanceof EntityHitResult ehr) {
                ho.add("entity", JsonUtil.toJsonSafe(ehr.getEntity()));
            }
            res.add("crosshair", ho);
        }
        return res;
    }

    public JsonObject getInventory(Minecraft mc) {
        JsonObject res = new JsonObject();
        LocalPlayer p = mc.player;
        if (p == null) {
            res.addProperty("ok", false);
            res.addProperty("error", "Not in game");
            return res;
        }
        Inventory inv = p.getInventory();
        res.addProperty("ok", true);
        res.addProperty("selectedSlot", inv.selected);

        JsonArray hotbar = new JsonArray();
        for (int i = 0; i < 9; i++) {
            hotbar.add(JsonUtil.itemStack(inv.getItem(i), i));
        }
        res.add("hotbar", hotbar);

        JsonArray main = new JsonArray();
        for (int i = 0; i < inv.items.size(); i++) {
            if (!inv.items.get(i).isEmpty()) {
                main.add(JsonUtil.itemStack(inv.items.get(i), i));
            }
        }
        res.add("nonEmptyItems", main);

        JsonArray armor = new JsonArray();
        for (int i = 0; i < inv.armor.size(); i++) {
            armor.add(JsonUtil.itemStack(inv.armor.get(i), 36 + i));
        }
        res.add("armor", armor);
        res.add("offhand", JsonUtil.itemStack(p.getOffhandItem(), 40));

        AbstractContainerMenu menu = p.containerMenu;
        if (menu != null) {
            JsonObject mo = new JsonObject();
            mo.addProperty("containerId", menu.containerId);
            mo.addProperty("class", menu.getClass().getName());
            mo.add("carried", JsonUtil.itemStack(menu.getCarried(), -1));
            JsonArray slots = new JsonArray();
            for (int i = 0; i < menu.slots.size(); i++) {
                Slot s = menu.slots.get(i);
                if (!s.getItem().isEmpty() || menu != p.inventoryMenu) {
                    slots.add(JsonUtil.itemStack(s.getItem(), i));
                }
            }
            mo.add("slots", slots);
            res.add("containerMenu", mo);
        }
        return res;
    }

    public JsonObject getNearbyEntities(Minecraft mc, double radius, String typeFilter, String nameFilter, boolean hostileOnly, boolean playersOnly, int limit) {
        JsonObject res = new JsonObject();
        LocalPlayer p = mc.player;
        ClientLevel level = mc.level;
        if (p == null || level == null) {
            res.addProperty("ok", false);
            res.addProperty("error", "Not in game");
            return res;
        }
        double r = Math.max(1.0, Math.min(128.0, radius));
        AABB box = p.getBoundingBox().inflate(r);
        List<Entity> found = level.getEntities(p, box, e -> {
            if (!e.isAlive()) return false;
            if (playersOnly && !(e instanceof Player)) return false;
            if (hostileOnly && !(e instanceof Enemy)) return false;
            String typeId = BuiltInRegistries.ENTITY_TYPE.getKey(e.getType()).toString().toLowerCase(Locale.ROOT);
            if (typeFilter != null && !typeFilter.isBlank() && !typeId.contains(typeFilter.toLowerCase(Locale.ROOT))) {
                return false;
            }
            if (nameFilter != null && !nameFilter.isBlank() && !e.getName().getString().toLowerCase(Locale.ROOT).contains(nameFilter.toLowerCase(Locale.ROOT))) {
                return false;
            }
            return true;
        });

        Vec3 pPos = p.position();
        found.sort(Comparator.comparingDouble(e -> e.position().distanceToSqr(pPos)));

        int lim = Math.max(1, Math.min(200, limit));
        JsonArray arr = new JsonArray();
        for (int i = 0; i < Math.min(found.size(), lim); i++) {
            Entity e = found.get(i);
            JsonObject eo = new JsonObject();
            eo.addProperty("id", e.getId());
            eo.addProperty("uuid", e.getStringUUID());
            eo.addProperty("type", BuiltInRegistries.ENTITY_TYPE.getKey(e.getType()).toString());
            eo.addProperty("class", e.getClass().getName());
            eo.addProperty("name", e.getName().getString());
            eo.add("pos", JsonUtil.vec3(e.position()));
            eo.addProperty("distance", JsonUtil.round3(e.position().distanceTo(pPos)));
            eo.addProperty("hostile", e instanceof Enemy);
            eo.addProperty("isPlayer", e instanceof Player);
            if (e instanceof LivingEntity le) {
                eo.addProperty("health", JsonUtil.round3(le.getHealth()));
                eo.addProperty("maxHealth", JsonUtil.round3(le.getMaxHealth()));
                eo.add("mainHand", JsonUtil.itemStack(le.getMainHandItem(), -1));
            }
            arr.add(eo);
        }
        res.addProperty("ok", true);
        res.addProperty("totalMatched", found.size());
        res.add("entities", arr);
        return res;
    }

    public JsonObject scanBlocks(Minecraft mc, int radius, String query, String exactId, int limit) {
        JsonObject res = new JsonObject();
        LocalPlayer p = mc.player;
        ClientLevel level = mc.level;
        if (p == null || level == null) {
            res.addProperty("ok", false);
            res.addProperty("error", "Not in game");
            return res;
        }
        int r = Math.max(1, Math.min(40, radius));
        int lim = Math.max(1, Math.min(200, limit));
        String needle = query == null ? "" : query.trim().toLowerCase(Locale.ROOT);
        String exact = exactId == null ? "" : exactId.trim().toLowerCase(Locale.ROOT);

        BlockPos center = p.blockPosition();
        record Match(BlockPos pos, String id, double distSq) {}
        List<Match> matches = new ArrayList<>();

        BlockPos.MutableBlockPos cursor = new BlockPos.MutableBlockPos();
        for (int dx = -r; dx <= r; dx++) {
            for (int dy = -Math.min(r, 16); dy <= Math.min(r, 16); dy++) {
                for (int dz = -r; dz <= r; dz++) {
                    cursor.set(center.getX() + dx, center.getY() + dy, center.getZ() + dz);
                    BlockState state = level.getBlockState(cursor);
                    if (state.isAir()) continue;
                    String id = BuiltInRegistries.BLOCK.getKey(state.getBlock()).toString();
                    String idLower = id.toLowerCase(Locale.ROOT);
                    boolean hit;
                    if (!exact.isEmpty()) {
                        hit = idLower.equals(exact);
                    } else if (!needle.isEmpty()) {
                        hit = idLower.contains(needle);
                    } else {
                        hit = !idLower.equals("minecraft:stone")
                                && !idLower.equals("minecraft:dirt")
                                && !idLower.equals("minecraft:grass_block")
                                && !idLower.equals("minecraft:deepslate")
                                && !idLower.equals("minecraft:bedrock");
                    }
                    if (hit) {
                        double d2 = dx * dx + dy * dy + dz * dz;
                        matches.add(new Match(cursor.immutable(), id, d2));
                    }
                }
            }
        }
        matches.sort(Comparator.comparingDouble(Match::distSq));
        JsonArray arr = new JsonArray();
        for (int i = 0; i < Math.min(matches.size(), lim); i++) {
            Match m = matches.get(i);
            JsonObject bo = new JsonObject();
            bo.addProperty("id", m.id());
            bo.add("pos", JsonUtil.blockPos(m.pos()));
            bo.addProperty("distance", JsonUtil.round3(Math.sqrt(m.distSq())));
            arr.add(bo);
        }
        res.addProperty("ok", true);
        res.addProperty("totalMatched", matches.size());
        res.add("blocks", arr);
        return res;
    }

    public JsonObject getBlockAt(Minecraft mc, int x, int y, int z) {
        JsonObject res = new JsonObject();
        ClientLevel level = mc.level;
        if (level == null) {
            res.addProperty("ok", false);
            res.addProperty("error", "Not in game");
            return res;
        }
        BlockPos pos = new BlockPos(x, y, z);
        BlockState state = level.getBlockState(pos);
        res.addProperty("ok", true);
        res.add("pos", JsonUtil.blockPos(pos));
        res.add("state", JsonUtil.blockState(state));
        res.addProperty("lightLevel", level.getMaxLocalRawBrightness(pos));
        BlockEntity be = level.getBlockEntity(pos);
        if (be != null) {
            JsonObject beObj = new JsonObject();
            beObj.addProperty("class", be.getClass().getName());
            try {
                CompoundTag tag = be.saveWithFullMetadata(level.registryAccess());
                beObj.add("nbt", JsonUtil.tagToJson(tag));
            } catch (Exception e) {
                beObj.addProperty("nbtError", e.toString());
            }
            res.add("blockEntity", beObj);
        }
        return res;
    }

    public JsonObject getWorldInfo(Minecraft mc) {
        JsonObject res = new JsonObject();
        ClientLevel level = mc.level;
        LocalPlayer p = mc.player;
        if (level == null || p == null) {
            res.addProperty("ok", true);
            res.addProperty("inGame", false);
            return res;
        }
        res.addProperty("ok", true);
        res.addProperty("inGame", true);
        res.addProperty("dimension", level.dimension().location().toString());
        res.addProperty("dayTime", level.getDayTime());
        res.addProperty("timeOfDay", level.getDayTime() % 24000L);
        res.addProperty("gameTime", level.getGameTime());
        res.addProperty("isRaining", level.isRaining());
        res.addProperty("isThundering", level.isThundering());
        res.addProperty("difficulty", level.getDifficulty().getKey());
        res.add("spawnPos", JsonUtil.blockPos(level.getSharedSpawnPos()));
        res.addProperty("loadedChunks", level.getChunkSource().getLoadedChunksCount());
        res.addProperty("entityCount", level.getEntityCount());
        if (mc.getCurrentServer() != null) {
            res.addProperty("serverAddress", mc.getCurrentServer().ip);
            res.addProperty("serverName", mc.getCurrentServer().name);
        } else {
            res.addProperty("singleplayer", mc.isLocalServer());
        }

        JsonArray online = new JsonArray();
        if (p.connection != null) {
            for (PlayerInfo info : p.connection.getOnlinePlayers()) {
                JsonObject po = new JsonObject();
                po.addProperty("name", info.getProfile().getName());
                po.addProperty("uuid", info.getProfile().getId().toString());
                po.addProperty("latency", info.getLatency());
                if (info.getGameMode() != null) {
                    po.addProperty("gameMode", info.getGameMode().getName());
                }
                online.add(po);
            }
        }
        res.add("onlinePlayers", online);
        return res;
    }

    public JsonObject getScreenInfo(Minecraft mc) {
        JsonObject res = new JsonObject();
        Screen screen = mc.screen;
        res.addProperty("ok", true);
        if (screen == null) {
            res.addProperty("open", false);
            return res;
        }
        res.addProperty("open", true);
        res.addProperty("class", screen.getClass().getName());
        res.addProperty("simpleName", screen.getClass().getSimpleName());
        res.addProperty("title", screen.getTitle().getString());
        res.addProperty("width", screen.width);
        res.addProperty("height", screen.height);

        JsonArray widgets = new JsonArray();
        int idx = 0;
        for (GuiEventListener child : screen.children()) {
            if (child instanceof AbstractWidget w) {
                JsonObject wo = new JsonObject();
                wo.addProperty("index", idx++);
                wo.addProperty("class", w.getClass().getSimpleName());
                wo.addProperty("message", w.getMessage().getString());
                wo.addProperty("x", w.getX());
                wo.addProperty("y", w.getY());
                wo.addProperty("width", w.getWidth());
                wo.addProperty("height", w.getHeight());
                wo.addProperty("active", w.active);
                wo.addProperty("visible", w.visible);
                widgets.add(wo);
            }
        }
        res.add("widgets", widgets);

        if (screen instanceof AbstractContainerScreen<?> cs) {
            AbstractContainerMenu menu = cs.getMenu();
            JsonArray slots = new JsonArray();
            for (int i = 0; i < menu.slots.size(); i++) {
                slots.add(JsonUtil.itemStack(menu.slots.get(i).getItem(), i));
            }
            res.addProperty("containerId", menu.containerId);
            res.addProperty("menuClass", menu.getClass().getName());
            res.add("slots", slots);
        }
        return res;
    }
}
