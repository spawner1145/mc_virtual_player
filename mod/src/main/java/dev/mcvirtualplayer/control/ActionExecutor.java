package dev.mcvirtualplayer.control;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import dev.mcvirtualplayer.bridge.JsonUtil;
import net.minecraft.client.KeyMapping;
import net.minecraft.client.Minecraft;
import net.minecraft.client.gui.components.AbstractWidget;
import net.minecraft.client.gui.components.events.GuiEventListener;
import net.minecraft.client.gui.screens.ConnectScreen;
import net.minecraft.client.gui.screens.Screen;
import net.minecraft.client.gui.screens.TitleScreen;
import net.minecraft.client.multiplayer.ClientLevel;
import net.minecraft.client.multiplayer.ServerData;
import net.minecraft.client.multiplayer.resolver.ServerAddress;
import net.minecraft.client.player.LocalPlayer;
import net.minecraft.client.server.IntegratedServer;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.network.protocol.game.ServerboundPlayerActionPacket;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.util.HttpUtil;
import net.minecraft.util.Mth;
import net.minecraft.world.InteractionHand;
import net.minecraft.world.InteractionResult;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.entity.player.Inventory;
import net.minecraft.world.inventory.AbstractContainerMenu;
import net.minecraft.world.inventory.ClickType;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.level.GameType;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.storage.LevelSummary;
import net.minecraft.world.phys.BlockHitResult;
import net.minecraft.world.phys.EntityHitResult;
import net.minecraft.world.phys.HitResult;
import net.minecraft.world.phys.Vec3;

import java.util.List;
import java.util.Locale;

public final class ActionExecutor {
    private static final ActionExecutor INSTANCE = new ActionExecutor();

    // Active mining task
    private volatile BlockPos miningPos = null;
    private volatile Direction miningFace = Direction.UP;
    private volatile int miningTimeoutTicks = 0;
    private volatile String miningStatus = "idle";

    private ActionExecutor() {}

    public static ActionExecutor get() {
        return INSTANCE;
    }

    public boolean hasActiveTask() {
        return miningPos != null;
    }

    public void cancelActiveTasks() {
        this.miningPos = null;
        this.miningTimeoutTicks = 0;
        this.miningStatus = "cancelled";
    }

    public void onClientTick(Minecraft mc) {
        if (miningPos != null) {
            tickMining(mc);
        }
    }

    private void tickMining(Minecraft mc) {
        LocalPlayer player = mc.player;
        ClientLevel level = mc.level;
        if (player == null || level == null || mc.gameMode == null) {
            miningPos = null;
            miningStatus = "aborted";
            return;
        }
        if (InputController.get().isHumanOverriding()) return;

        BlockState state = level.getBlockState(miningPos);
        if (state.isAir()) {
            miningPos = null;
            miningStatus = "broken";
            return;
        }
        if (--miningTimeoutTicks <= 0) {
            mc.gameMode.stopDestroyBlock();
            miningPos = null;
            miningStatus = "timeout";
            return;
        }

        aimAt(player, Vec3.atCenterOf(miningPos));
        boolean stillBreaking = mc.gameMode.continueDestroyBlock(miningPos, miningFace);
        player.swing(InteractionHand.MAIN_HAND);
        if (!stillBreaking && level.getBlockState(miningPos).isAir()) {
            miningPos = null;
            miningStatus = "broken";
        }
    }

    public void aimAt(LocalPlayer player, Vec3 target) {
        Vec3 eye = player.getEyePosition();
        double dx = target.x - eye.x;
        double dy = target.y - eye.y;
        double dz = target.z - eye.z;
        double horiz = Math.sqrt(dx * dx + dz * dz);
        float yaw = (float) (Mth.atan2(dz, dx) * (180.0 / Math.PI)) - 90.0f;
        float pitch = (float) (-(Mth.atan2(dy, horiz) * (180.0 / Math.PI)));
        player.setYRot(yaw);
        player.setXRot(Mth.clamp(pitch, -90f, 90f));
        player.setYHeadRot(yaw);
    }

    public JsonObject connectServer(Minecraft mc, String address, String name) {
        JsonObject res = new JsonObject();
        if (address == null || address.isBlank()) {
            res.addProperty("ok", false);
            res.addProperty("error", "address is required");
            return res;
        }
        if (mc.level != null) {
            mc.level.disconnect();
            mc.disconnect(new TitleScreen());
        }
        ServerAddress parsed = ServerAddress.parseString(address.trim());
        ServerData serverData = new ServerData(
                (name == null || name.isBlank()) ? address.trim() : name.trim(),
                address.trim(),
                ServerData.Type.OTHER
        );
        ConnectScreen.startConnecting(new TitleScreen(), mc, parsed, serverData, false, null);
        res.addProperty("ok", true);
        res.addProperty("address", address.trim());
        res.addProperty("host", parsed.getHost());
        res.addProperty("port", parsed.getPort());
        return res;
    }

    public JsonObject disconnect(Minecraft mc) {
        JsonObject res = new JsonObject();
        InputController.get().stopAll();
        if (mc.level != null) {
            mc.level.disconnect();
            mc.disconnect(new TitleScreen());
            res.addProperty("disconnected", true);
        } else {
            mc.setScreen(new TitleScreen());
            res.addProperty("disconnected", false);
        }
        res.addProperty("ok", true);
        return res;
    }

    public JsonObject joinSingleplayer(Minecraft mc, String worldName, boolean listOnly) {
        JsonObject res = new JsonObject();
        try {
            var levelList = mc.getLevelSource().findLevelCandidates();
            List<LevelSummary> summaries = mc.getLevelSource().loadLevelSummaries(levelList).join();
            JsonArray arr = new JsonArray();
            LevelSummary match = null;
            for (LevelSummary s : summaries) {
                JsonObject item = new JsonObject();
                item.addProperty("folder", s.getLevelId());
                item.addProperty("name", s.getLevelName());
                item.addProperty("lastPlayed", s.getLastPlayed());
                item.addProperty("gameMode", s.getGameMode().getName());
                arr.add(item);
                if (worldName != null && !worldName.isBlank()) {
                    if (s.getLevelId().equalsIgnoreCase(worldName) || s.getLevelName().equalsIgnoreCase(worldName)) {
                        match = s;
                    }
                }
            }
            res.add("worlds", arr);
            if (listOnly || worldName == null || worldName.isBlank()) {
                res.addProperty("ok", true);
                return res;
            }
            if (match == null) {
                res.addProperty("ok", false);
                res.addProperty("error", "World not found: " + worldName);
                return res;
            }
            if (mc.level != null) {
                mc.level.disconnect();
                mc.disconnect(new TitleScreen());
            }
            mc.createWorldOpenFlows().openWorld(match.getLevelId(), () -> mc.setScreen(new TitleScreen()));
            res.addProperty("ok", true);
            res.addProperty("opening", match.getLevelId());
            return res;
        } catch (Exception e) {
            res.addProperty("ok", false);
            res.addProperty("error", e.toString());
            return res;
        }
    }

    public JsonObject openLan(Minecraft mc, int port, String gameModeName, boolean allowCommands, boolean onlineMode) {
        JsonObject res = new JsonObject();
        IntegratedServer server = mc.getSingleplayerServer();
        if (server == null) {
            res.addProperty("ok", false);
            res.addProperty("error", "Not hosting a local singleplayer world");
            return res;
        }
        server.setUsesAuthentication(onlineMode);
        GameType gt = GameType.byName(gameModeName == null ? "survival" : gameModeName.toLowerCase(Locale.ROOT), GameType.SURVIVAL);
        int targetPort = port > 0 ? port : (server.isPublished() ? server.getPort() : HttpUtil.getAvailablePort());
        boolean published = server.isPublished() || server.publishServer(gt, allowCommands, targetPort);
        res.addProperty("ok", published);
        res.addProperty("port", server.getPort() > 0 ? server.getPort() : targetPort);
        res.addProperty("address", "127.0.0.1:" + (server.getPort() > 0 ? server.getPort() : targetPort));
        res.addProperty("onlineMode", server.usesAuthentication());
        res.addProperty("allowCommands", allowCommands);
        res.addProperty("gameMode", gt.getName());
        return res;
    }

    public JsonObject respawn(Minecraft mc) {
        JsonObject res = new JsonObject();
        if (mc.player == null) {
            res.addProperty("ok", false);
            res.addProperty("error", "Not in game");
            return res;
        }
        mc.player.respawn();
        mc.setScreen(null);
        res.addProperty("ok", true);
        return res;
    }

    public JsonObject lookAt(Minecraft mc, Double x, Double y, Double z, Integer entityId, Float yaw, Float pitch, float speed) {
        JsonObject res = new JsonObject();
        LocalPlayer player = mc.player;
        if (player == null || mc.level == null) {
            res.addProperty("ok", false);
            res.addProperty("error", "Not in game");
            return res;
        }
        if (entityId != null) {
            Entity e = mc.level.getEntity(entityId);
            if (e == null) {
                res.addProperty("ok", false);
                res.addProperty("error", "Entity not found: " + entityId);
                return res;
            }
            Vec3 target = e.getEyePosition();
            x = target.x;
            y = target.y;
            z = target.z;
        }
        if (x != null && y != null && z != null) {
            Vec3 eye = player.getEyePosition();
            double dx = x - eye.x;
            double dy = y - eye.y;
            double dz = z - eye.z;
            double horiz = Math.sqrt(dx * dx + dz * dz);
            float calcYaw = (float) (Mth.atan2(dz, dx) * (180.0 / Math.PI)) - 90.0f;
            float calcPitch = (float) (-(Mth.atan2(dy, horiz) * (180.0 / Math.PI)));
            if (speed <= 0 || speed >= 360) {
                player.setYRot(calcYaw);
                player.setXRot(Mth.clamp(calcPitch, -90f, 90f));
                player.setYHeadRot(calcYaw);
            } else {
                InputController.get().setLookTarget(calcYaw, calcPitch, speed);
            }
            res.addProperty("yaw", JsonUtil.round3(calcYaw));
            res.addProperty("pitch", JsonUtil.round3(calcPitch));
            res.addProperty("ok", true);
            return res;
        }
        if (yaw != null || pitch != null) {
            float targetY = yaw != null ? yaw : player.getYRot();
            float targetP = pitch != null ? Mth.clamp(pitch, -90f, 90f) : player.getXRot();
            if (speed <= 0 || speed >= 360) {
                player.setYRot(targetY);
                player.setXRot(targetP);
                player.setYHeadRot(targetY);
            } else {
                InputController.get().setLookTarget(targetY, targetP, speed);
            }
            res.addProperty("yaw", JsonUtil.round3(targetY));
            res.addProperty("pitch", JsonUtil.round3(targetP));
            res.addProperty("ok", true);
            return res;
        }
        res.addProperty("ok", false);
        res.addProperty("error", "Provide (x,y,z), entityId, or (yaw,pitch)");
        return res;
    }

    public JsonObject attack(Minecraft mc, Integer entityId, boolean aim) {
        JsonObject res = new JsonObject();
        LocalPlayer player = mc.player;
        if (player == null || mc.level == null || mc.gameMode == null) {
            res.addProperty("ok", false);
            res.addProperty("error", "Not in game");
            return res;
        }
        if (entityId != null) {
            Entity target = mc.level.getEntity(entityId);
            if (target == null) {
                res.addProperty("ok", false);
                res.addProperty("error", "Entity not found: " + entityId);
                return res;
            }
            if (aim) aimAt(player, target.getEyePosition());
            mc.gameMode.attack(player, target);
            player.swing(InteractionHand.MAIN_HAND);
            res.addProperty("ok", true);
            res.addProperty("attackedEntityId", entityId);
            res.addProperty("attackedName", target.getName().getString());
            return res;
        }
        HitResult hit = mc.hitResult;
        if (hit instanceof EntityHitResult ehr) {
            mc.gameMode.attack(player, ehr.getEntity());
            player.swing(InteractionHand.MAIN_HAND);
            res.addProperty("ok", true);
            res.addProperty("attackedEntityId", ehr.getEntity().getId());
            return res;
        }
        player.swing(InteractionHand.MAIN_HAND);
        InputController.get().clickKey(mc.options.keyAttack.getName(), 1);
        res.addProperty("ok", true);
        res.addProperty("swung", true);
        return res;
    }

    public JsonObject useItem(Minecraft mc, String handName, int holdTicks) {
        JsonObject res = new JsonObject();
        LocalPlayer player = mc.player;
        if (player == null || mc.gameMode == null) {
            res.addProperty("ok", false);
            res.addProperty("error", "Not in game");
            return res;
        }
        InteractionHand hand = "OFF_HAND".equalsIgnoreCase(handName) ? InteractionHand.OFF_HAND : InteractionHand.MAIN_HAND;
        if (holdTicks > 1) {
            InputController.get().holdKey(mc.options.keyUse.getName(), holdTicks);
            InteractionResult r = mc.gameMode.useItem(player, hand);
            res.addProperty("ok", true);
            res.addProperty("result", r.name());
            res.addProperty("holdingTicks", holdTicks);
            return res;
        }
        InteractionResult r = mc.gameMode.useItem(player, hand);
        if (r.shouldSwing()) player.swing(hand);
        res.addProperty("ok", true);
        res.addProperty("result", r.name());
        return res;
    }

    public JsonObject mineBlock(Minecraft mc, int x, int y, int z, String faceName, int timeoutTicks) {
        JsonObject res = new JsonObject();
        LocalPlayer player = mc.player;
        if (player == null || mc.level == null || mc.gameMode == null) {
            res.addProperty("ok", false);
            res.addProperty("error", "Not in game");
            return res;
        }
        BlockPos pos = new BlockPos(x, y, z);
        BlockState state = mc.level.getBlockState(pos);
        if (state.isAir()) {
            res.addProperty("ok", true);
            res.addProperty("status", "already_air");
            return res;
        }
        Direction face = parseDirection(faceName, Direction.UP);
        aimAt(player, Vec3.atCenterOf(pos));
        mc.gameMode.startDestroyBlock(pos, face);
        player.swing(InteractionHand.MAIN_HAND);

        if (mc.level.getBlockState(pos).isAir()) {
            miningPos = null;
            miningStatus = "broken";
            res.addProperty("ok", true);
            res.addProperty("status", "broken_instantly");
            return res;
        }
        this.miningPos = pos;
        this.miningFace = face;
        this.miningTimeoutTicks = Math.max(10, timeoutTicks);
        this.miningStatus = "mining";
        res.addProperty("ok", true);
        res.addProperty("status", "mining_started");
        res.add("pos", JsonUtil.blockPos(pos));
        res.addProperty("block", BuiltInRegistries.BLOCK.getKey(state.getBlock()).toString());
        return res;
    }

    public JsonObject placeOrInteractBlock(Minecraft mc, int x, int y, int z, String faceName, String handName, Integer slot, String itemId) {
        JsonObject res = new JsonObject();
        LocalPlayer player = mc.player;
        if (player == null || mc.level == null || mc.gameMode == null) {
            res.addProperty("ok", false);
            res.addProperty("error", "Not in game");
            return res;
        }
        if (slot != null || (itemId != null && !itemId.isBlank())) {
            selectHotbar(mc, slot, itemId);
        }
        BlockPos pos = new BlockPos(x, y, z);
        Direction face = parseDirection(faceName, Direction.UP);
        Vec3 hitVec = Vec3.atCenterOf(pos).add(face.getStepX() * 0.5, face.getStepY() * 0.5, face.getStepZ() * 0.5);
        aimAt(player, hitVec);
        BlockHitResult bhr = new BlockHitResult(hitVec, face, pos, false);
        InteractionHand hand = "OFF_HAND".equalsIgnoreCase(handName) ? InteractionHand.OFF_HAND : InteractionHand.MAIN_HAND;
        InteractionResult r = mc.gameMode.useItemOn(player, hand, bhr);
        if (r.shouldSwing()) player.swing(hand);
        res.addProperty("ok", true);
        res.addProperty("result", r.name());
        res.add("pos", JsonUtil.blockPos(pos));
        res.addProperty("face", face.getName());
        return res;
    }

    public JsonObject interactEntity(Minecraft mc, int entityId, String handName) {
        JsonObject res = new JsonObject();
        LocalPlayer player = mc.player;
        if (player == null || mc.level == null || mc.gameMode == null) {
            res.addProperty("ok", false);
            res.addProperty("error", "Not in game");
            return res;
        }
        Entity target = mc.level.getEntity(entityId);
        if (target == null) {
            res.addProperty("ok", false);
            res.addProperty("error", "Entity not found: " + entityId);
            return res;
        }
        aimAt(player, target.getEyePosition());
        InteractionHand hand = "OFF_HAND".equalsIgnoreCase(handName) ? InteractionHand.OFF_HAND : InteractionHand.MAIN_HAND;
        InteractionResult r = mc.gameMode.interact(player, target, hand);
        if (r.shouldSwing()) player.swing(hand);
        res.addProperty("ok", true);
        res.addProperty("result", r.name());
        res.addProperty("entityName", target.getName().getString());
        return res;
    }

    public JsonObject selectHotbar(Minecraft mc, Integer slot, String itemId) {
        JsonObject res = new JsonObject();
        LocalPlayer player = mc.player;
        if (player == null) {
            res.addProperty("ok", false);
            res.addProperty("error", "Not in game");
            return res;
        }
        Inventory inv = player.getInventory();
        if (slot != null) {
            int s = Mth.clamp(slot, 0, 8);
            inv.selected = s;
            res.addProperty("ok", true);
            res.addProperty("selectedSlot", s);
            res.add("heldItem", JsonUtil.itemStack(inv.getSelected(), s));
            return res;
        }
        if (itemId != null && !itemId.isBlank()) {
            String needle = itemId.toLowerCase(Locale.ROOT);
            for (int i = 0; i < 9; i++) {
                ItemStack st = inv.getItem(i);
                if (!st.isEmpty()) {
                    ResourceLocation id = BuiltInRegistries.ITEM.getKey(st.getItem());
                    if (id.toString().toLowerCase(Locale.ROOT).contains(needle)
                            || st.getHoverName().getString().toLowerCase(Locale.ROOT).contains(needle)) {
                        inv.selected = i;
                        res.addProperty("ok", true);
                        res.addProperty("selectedSlot", i);
                        res.add("heldItem", JsonUtil.itemStack(st, i));
                        return res;
                    }
                }
            }
            res.addProperty("ok", false);
            res.addProperty("error", "Item not found in hotbar: " + itemId);
            return res;
        }
        res.addProperty("ok", false);
        res.addProperty("error", "Provide slot (0..8) or itemId");
        return res;
    }

    public JsonObject inventoryClick(Minecraft mc, int slotIndex, int button, String clickTypeName) {
        JsonObject res = new JsonObject();
        LocalPlayer player = mc.player;
        if (player == null || mc.gameMode == null) {
            res.addProperty("ok", false);
            res.addProperty("error", "Not in game");
            return res;
        }
        AbstractContainerMenu menu = player.containerMenu;
        ClickType type;
        try {
            type = ClickType.valueOf(clickTypeName == null ? "PICKUP" : clickTypeName.toUpperCase(Locale.ROOT));
        } catch (Exception e) {
            type = ClickType.PICKUP;
        }
        mc.gameMode.handleInventoryMouseClick(menu.containerId, slotIndex, button, type, player);
        res.addProperty("ok", true);
        res.addProperty("containerId", menu.containerId);
        res.addProperty("slotIndex", slotIndex);
        res.addProperty("clickType", type.name());
        return res;
    }

    public JsonObject dropOrSwap(Minecraft mc, String action, boolean all) {
        JsonObject res = new JsonObject();
        LocalPlayer player = mc.player;
        if (player == null || player.connection == null) {
            res.addProperty("ok", false);
            res.addProperty("error", "Not in game");
            return res;
        }
        if ("swap_offhand".equalsIgnoreCase(action)) {
            player.connection.send(new ServerboundPlayerActionPacket(
                    ServerboundPlayerActionPacket.Action.SWAP_ITEM_WITH_OFFHAND,
                    BlockPos.ZERO,
                    Direction.DOWN
            ));
            res.addProperty("ok", true);
            res.addProperty("action", "swap_offhand");
            return res;
        }
        boolean dropped = player.drop(all);
        res.addProperty("ok", true);
        res.addProperty("action", "drop");
        res.addProperty("dropped", dropped);
        return res;
    }

    public JsonObject sendChat(Minecraft mc, String message) {
        JsonObject res = new JsonObject();
        LocalPlayer player = mc.player;
        if (player == null || player.connection == null) {
            res.addProperty("ok", false);
            res.addProperty("error", "Not in game");
            return res;
        }
        if (message == null || message.isBlank()) {
            res.addProperty("ok", false);
            res.addProperty("error", "message is empty");
            return res;
        }
        if (message.startsWith("/")) {
            player.connection.sendCommand(message.substring(1));
            res.addProperty("type", "command");
        } else {
            player.connection.sendChat(message);
            res.addProperty("type", "chat");
        }
        res.addProperty("ok", true);
        res.addProperty("sent", message);
        return res;
    }

    public JsonObject screenAction(Minecraft mc, String action, Integer widgetIndex, String widgetText, Double x, Double y, Integer button, String text, Integer keyCode) {
        JsonObject res = new JsonObject();
        Screen screen = mc.screen;
        if ("open_pause".equalsIgnoreCase(action) || "open_esc".equalsIgnoreCase(action)) {
            if (mc.level == null) {
                res.addProperty("ok", false);
                res.addProperty("error", "Not in game");
                return res;
            }
            mc.pauseGame(false);
            res.addProperty("ok", true);
            res.addProperty("openedPauseMenu", true);
            res.addProperty("screen", mc.screen == null ? null : mc.screen.getClass().getSimpleName());
            return res;
        }
        if ("close".equalsIgnoreCase(action) || "resume".equalsIgnoreCase(action)) {
            if (mc.player != null && screen instanceof net.minecraft.client.gui.screens.inventory.AbstractContainerScreen<?>) {
                mc.player.closeContainer();
            } else if (screen != null) {
                screen.onClose();
            }
            mc.setScreen(null);
            res.addProperty("ok", true);
            res.addProperty("closed", true);
            return res;
        }
        if (screen == null) {
            res.addProperty("ok", false);
            res.addProperty("error", "No screen is currently open");
            return res;
        }
        int btn = button != null ? button : 0;
        switch (action == null ? "" : action.toLowerCase(Locale.ROOT)) {
            case "click_widget" -> {
                List<? extends GuiEventListener> children = screen.children();
                int idx = 0;
                for (GuiEventListener child : children) {
                    if (child instanceof AbstractWidget w) {
                        boolean matchByIndex = widgetIndex != null && idx == widgetIndex;
                        boolean matchByText = widgetText != null && !widgetText.isBlank()
                                && w.getMessage().getString().toLowerCase(Locale.ROOT).contains(widgetText.toLowerCase(Locale.ROOT));
                        if (matchByIndex || matchByText) {
                            double cx = w.getX() + w.getWidth() / 2.0;
                            double cy = w.getY() + w.getHeight() / 2.0;
                            boolean handled = w.mouseClicked(cx, cy, btn);
                            if (!handled) {
                                screen.mouseClicked(cx, cy, btn);
                            }
                            res.addProperty("ok", true);
                            res.addProperty("clickedWidget", w.getMessage().getString());
                            res.addProperty("index", idx);
                            return res;
                        }
                        idx++;
                    }
                }
                res.addProperty("ok", false);
                res.addProperty("error", "Widget not found");
                return res;
            }
            case "click_xy" -> {
                double cx = x != null ? x : screen.width / 2.0;
                double cy = y != null ? y : screen.height / 2.0;
                boolean handled = screen.mouseClicked(cx, cy, btn);
                screen.mouseReleased(cx, cy, btn);
                res.addProperty("ok", true);
                res.addProperty("handled", handled);
                return res;
            }
            case "type_text" -> {
                if (text != null) {
                    for (char c : text.toCharArray()) {
                        screen.charTyped(c, 0);
                    }
                }
                res.addProperty("ok", true);
                res.addProperty("typed", text == null ? "" : text);
                return res;
            }
            case "key_press" -> {
                int code = keyCode != null ? keyCode : 256; // ESC default
                boolean handled = screen.keyPressed(code, 0, 0);
                screen.keyReleased(code, 0, 0);
                res.addProperty("ok", true);
                res.addProperty("handled", handled);
                return res;
            }
            default -> {
                res.addProperty("ok", false);
                res.addProperty("error", "Unknown screen action: " + action);
                return res;
            }
        }
    }

    public JsonObject triggerKeybind(Minecraft mc, String keyName, String action, int durationTicks) {
        JsonObject res = new JsonObject();
        if (keyName == null || keyName.isBlank()) {
            res.addProperty("ok", false);
            res.addProperty("error", "keyName is required");
            return res;
        }
        // Match exact name or substring across ALL vanilla + mod keyMappings
        String resolved = keyName;
        String needle = keyName.toLowerCase(Locale.ROOT);
        KeyMapping matched = null;
        for (KeyMapping km : mc.options.keyMappings) {
            if (km.getName().equalsIgnoreCase(keyName)) {
                matched = km;
                break;
            }
            if (matched == null && (km.getName().toLowerCase(Locale.ROOT).contains(needle)
                    || km.getTranslatedKeyMessage().getString().toLowerCase(Locale.ROOT).contains(needle))) {
                matched = km;
            }
        }
        if (matched != null) {
            resolved = matched.getName();
        }

        String act = action == null ? "click" : action.toLowerCase(Locale.ROOT);
        switch (act) {
            case "hold" -> InputController.get().holdKey(resolved, durationTicks);
            case "release" -> InputController.get().releaseKey(resolved);
            default -> InputController.get().clickKey(resolved, Math.max(1, durationTicks > 10 ? 1 : durationTicks));
        }

        res.addProperty("ok", true);
        res.addProperty("keyName", resolved);
        res.addProperty("matchedRegisteredKey", matched != null);
        res.addProperty("action", act);
        res.addProperty("durationTicks", durationTicks);
        return res;
    }

    public String getMiningStatus() {
        return miningStatus;
    }

    private static Direction parseDirection(String face, Direction fallback) {
        if (face == null) return fallback;
        Direction d = Direction.byName(face.toLowerCase(Locale.ROOT));
        return d != null ? d : fallback;
    }
}
