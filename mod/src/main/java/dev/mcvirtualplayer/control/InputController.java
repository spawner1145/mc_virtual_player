package dev.mcvirtualplayer.control;

import dev.mcvirtualplayer.config.BotRuntimeConfig;
import net.minecraft.client.Minecraft;
import net.minecraft.client.player.KeyboardInput;
import net.minecraft.client.player.LocalPlayer;
import net.minecraft.util.Mth;

import java.util.Map;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicInteger;

public final class InputController {
    private static final InputController INSTANCE = new InputController();

    private volatile int tickCounter = 0;
    private volatile long lastHumanInputMs = 0L;

    // Virtual movement state
    private volatile float virtualForward = 0f;
    private volatile float virtualStrafe = 0f;
    private volatile boolean virtualJump = false;
    private volatile boolean virtualSneak = false;
    private volatile boolean virtualSprint = false;
    private volatile boolean movementActive = false;
    private volatile int movementExpireTick = -1; // -1 = indefinite

    // Smooth look target
    private volatile boolean lookTargetActive = false;
    private volatile float targetYaw = 0f;
    private volatile float targetPitch = 0f;
    private volatile float lookTurnSpeed = 180f;

    // Virtual KeyMappings (works for vanilla + ALL mod KeyMappings!)
    private final Map<String, Integer> heldKeysUntilTick = new ConcurrentHashMap<>();
    private final Set<String> permanentHeldKeys = ConcurrentHashMap.newKeySet();
    private final Map<String, AtomicInteger> pendingKeyClicks = new ConcurrentHashMap<>();

    private InputController() {}

    public static InputController get() {
        return INSTANCE;
    }

    public int getTickCounter() {
        return tickCounter;
    }

    public void markHumanInput() {
        this.lastHumanInputMs = System.currentTimeMillis();
    }

    public long getHumanIdleMs() {
        if (lastHumanInputMs == 0L) return Long.MAX_VALUE;
        return Math.max(0L, System.currentTimeMillis() - lastHumanInputMs);
    }

    public boolean isHumanOverriding() {
        BotRuntimeConfig cfg = BotRuntimeConfig.get();
        if (!BotRuntimeConfig.MODE_HUMAN_COPILOT.equals(cfg.getMode())) {
            return false;
        }
        if (!BotRuntimeConfig.POLICY_YIELD_ON_HUMAN.equals(cfg.getHumanPolicy())) {
            return false;
        }
        return getHumanIdleMs() < cfg.getHumanYieldMs();
    }

    public boolean shouldPreventMouseGrab() {
        return BotRuntimeConfig.get().isPreventMouseGrab();
    }

    public boolean hasActiveVirtualControl() {
        return movementActive
                || lookTargetActive
                || !heldKeysUntilTick.isEmpty()
                || !permanentHeldKeys.isEmpty()
                || !pendingKeyClicks.isEmpty()
                || PathNavigator.get().isActive()
                || ActionExecutor.get().hasActiveTask();
    }

    public void setMovement(float forward, float strafe, boolean jump, boolean sneak, boolean sprint, int durationTicks) {
        this.virtualForward = Mth.clamp(forward, -1f, 1f);
        this.virtualStrafe = Mth.clamp(strafe, -1f, 1f);
        this.virtualJump = jump;
        this.virtualSneak = sneak;
        this.virtualSprint = sprint;
        this.movementActive = true;
        this.movementExpireTick = durationTicks > 0 ? this.tickCounter + durationTicks : -1;
    }

    public void clearMovement() {
        this.virtualForward = 0f;
        this.virtualStrafe = 0f;
        this.virtualJump = false;
        this.virtualSneak = false;
        this.virtualSprint = false;
        this.movementActive = false;
        this.movementExpireTick = -1;
    }

    public void stopAll() {
        clearMovement();
        this.lookTargetActive = false;
        this.heldKeysUntilTick.clear();
        this.permanentHeldKeys.clear();
        this.pendingKeyClicks.clear();
        PathNavigator.get().stop("stopped");
        ActionExecutor.get().cancelActiveTasks();
    }

    public void setLookTarget(float yaw, float pitch, float maxDegPerTick) {
        this.targetYaw = Mth.wrapDegrees(yaw);
        this.targetPitch = Mth.clamp(pitch, -90f, 90f);
        this.lookTurnSpeed = maxDegPerTick <= 0 ? 360f : maxDegPerTick;
        this.lookTargetActive = true;
    }

    public void clickKey(String keyName, int count) {
        if (keyName == null || keyName.isBlank()) return;
        int n = Math.max(1, count);
        pendingKeyClicks.computeIfAbsent(keyName, k -> new AtomicInteger()).addAndGet(n);
        // Also briefly mark key down for 2 ticks so mods checking isDown() see it
        holdKey(keyName, 2);
    }

    public void holdKey(String keyName, int durationTicks) {
        if (keyName == null || keyName.isBlank()) return;
        if (durationTicks <= 0) {
            permanentHeldKeys.add(keyName);
            heldKeysUntilTick.remove(keyName);
        } else {
            permanentHeldKeys.remove(keyName);
            heldKeysUntilTick.put(keyName, this.tickCounter + durationTicks);
        }
    }

    public void releaseKey(String keyName) {
        if (keyName == null || keyName.isBlank()) return;
        permanentHeldKeys.remove(keyName);
        heldKeysUntilTick.remove(keyName);
        pendingKeyClicks.remove(keyName);
    }

    public boolean isVirtualKeyDown(String keyName) {
        if (isHumanOverriding()) return false;
        if (permanentHeldKeys.contains(keyName)) return true;
        Integer expire = heldKeysUntilTick.get(keyName);
        if (expire != null) {
            if (tickCounter <= expire) {
                return true;
            }
            heldKeysUntilTick.remove(keyName, expire);
        }
        return false;
    }

    public boolean consumeVirtualClick(String keyName) {
        if (isHumanOverriding()) return false;
        AtomicInteger counter = pendingKeyClicks.get(keyName);
        if (counter == null) return false;
        while (true) {
            int cur = counter.get();
            if (cur <= 0) {
                pendingKeyClicks.remove(keyName, counter);
                return false;
            }
            if (counter.compareAndSet(cur, cur - 1)) {
                if (cur - 1 <= 0) {
                    pendingKeyClicks.remove(keyName, counter);
                }
                return true;
            }
        }
    }

    public void applyToKeyboardInput(KeyboardInput input, boolean isSneaking, float sneakingSpeedMultiplier) {
        boolean humanMoved = input.up || input.down || input.left || input.right || input.jumping || input.shiftKeyDown;
        if (humanMoved) {
            markHumanInput();
        }
        if (!movementActive || isHumanOverriding()) {
            return;
        }

        BotRuntimeConfig cfg = BotRuntimeConfig.get();
        boolean merge = BotRuntimeConfig.MODE_HUMAN_COPILOT.equals(cfg.getMode())
                && BotRuntimeConfig.POLICY_ASSIST_MERGE.equals(cfg.getHumanPolicy());

        if (merge && humanMoved) {
            if (virtualForward > 0.1f && !input.down) input.up = true;
            if (virtualForward < -0.1f && !input.up) input.down = true;
            if (virtualStrafe > 0.1f && !input.right) input.left = true;
            if (virtualStrafe < -0.1f && !input.left) input.right = true;
            input.jumping = input.jumping || virtualJump;
            input.shiftKeyDown = input.shiftKeyDown || virtualSneak;

            float fwd = (input.up == input.down) ? 0f : (input.up ? 1f : -1f);
            float str = (input.left == input.right) ? 0f : (input.left ? 1f : -1f);
            input.forwardImpulse = fwd;
            input.leftImpulse = str;
        } else {
            input.up = virtualForward > 0.1f;
            input.down = virtualForward < -0.1f;
            input.left = virtualStrafe > 0.1f;
            input.right = virtualStrafe < -0.1f;
            input.jumping = virtualJump;
            input.shiftKeyDown = virtualSneak;
            input.forwardImpulse = virtualForward;
            input.leftImpulse = virtualStrafe;
        }

        if (isSneaking || input.shiftKeyDown) {
            input.leftImpulse *= sneakingSpeedMultiplier;
            input.forwardImpulse *= sneakingSpeedMultiplier;
        }
    }

    public void onClientTick(Minecraft mc) {
        tickCounter++;

        if (movementActive && movementExpireTick >= 0 && tickCounter > movementExpireTick) {
            clearMovement();
        }

        heldKeysUntilTick.entrySet().removeIf(e -> tickCounter > e.getValue());

        LocalPlayer player = mc.player;
        if (player == null) {
            return;
        }

        // Smooth camera interpolation
        if (lookTargetActive && !isHumanOverriding()) {
            float curYaw = player.getYRot();
            float curPitch = player.getXRot();
            float dy = Mth.wrapDegrees(targetYaw - curYaw);
            float dp = targetPitch - curPitch;
            if (Math.abs(dy) <= lookTurnSpeed && Math.abs(dp) <= lookTurnSpeed) {
                player.setYRot(targetYaw);
                player.setXRot(targetPitch);
                player.setYHeadRot(targetYaw);
                lookTargetActive = false;
            } else {
                float nextYaw = curYaw + Mth.clamp(dy, -lookTurnSpeed, lookTurnSpeed);
                float nextPitch = Mth.clamp(curPitch + Mth.clamp(dp, -lookTurnSpeed, lookTurnSpeed), -90f, 90f);
                player.setYRot(nextYaw);
                player.setXRot(nextPitch);
                player.setYHeadRot(nextYaw);
            }
        }

        // Apply sprint when moving forward
        if (movementActive && virtualSprint && virtualForward > 0.1f && !virtualSneak && !isHumanOverriding()) {
            player.setSprinting(true);
        }

        // Tick navigator and continuous actions
        PathNavigator.get().onClientTick(mc);
        ActionExecutor.get().onClientTick(mc);
    }
}
