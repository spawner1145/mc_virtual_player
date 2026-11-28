package dev.mcvirtualplayer.control;

import com.google.gson.JsonObject;
import dev.mcvirtualplayer.bridge.JsonUtil;
import net.minecraft.client.Minecraft;
import net.minecraft.client.multiplayer.ClientLevel;
import net.minecraft.client.player.LocalPlayer;
import net.minecraft.core.BlockPos;
import net.minecraft.util.Mth;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.phys.Vec3;

public final class PathNavigator {
    private static final PathNavigator INSTANCE = new PathNavigator();

    private volatile boolean active = false;
    private volatile Vec3 targetPos = null;
    private volatile int followEntityId = -1;
    private volatile double arrivalRange = 1.6;
    private volatile boolean sprint = true;
    private volatile int ticksRemaining = 0;
    private volatile String status = "idle";

    private Vec3 lastCheckPos = null;
    private int stuckTicks = 0;
    private int unstuckStrafeTicks = 0;
    private float unstuckStrafeDir = 1f;

    private PathNavigator() {}

    public static PathNavigator get() {
        return INSTANCE;
    }

    public boolean isActive() {
        return active;
    }

    public void navigateTo(double x, double y, double z, double range, boolean sprint, int timeoutTicks) {
        this.targetPos = new Vec3(x, y, z);
        this.followEntityId = -1;
        this.arrivalRange = Math.max(0.5, range);
        this.sprint = sprint;
        this.ticksRemaining = Math.max(20, timeoutTicks);
        this.lastCheckPos = null;
        this.stuckTicks = 0;
        this.unstuckStrafeTicks = 0;
        this.status = "navigating";
        this.active = true;
    }

    public void followEntity(int entityId, double range, boolean sprint, int timeoutTicks) {
        this.followEntityId = entityId;
        this.targetPos = null;
        this.arrivalRange = Math.max(1.0, range);
        this.sprint = sprint;
        this.ticksRemaining = Math.max(20, timeoutTicks);
        this.lastCheckPos = null;
        this.stuckTicks = 0;
        this.unstuckStrafeTicks = 0;
        this.status = "following";
        this.active = true;
    }

    public void stop(String reason) {
        this.active = false;
        this.status = reason == null ? "stopped" : reason;
        InputController.get().clearMovement();
    }

    public JsonObject getStatusJson(Minecraft mc) {
        JsonObject o = new JsonObject();
        o.addProperty("active", active);
        o.addProperty("status", status);
        o.addProperty("ticksRemaining", ticksRemaining);
        o.addProperty("followEntityId", followEntityId);
        if (targetPos != null) {
            o.add("target", JsonUtil.vec3(targetPos));
            if (mc.player != null) {
                o.addProperty("distance", JsonUtil.round3(mc.player.position().distanceTo(targetPos)));
            }
        }
        return o;
    }

    public void onClientTick(Minecraft mc) {
        if (!active) return;
        LocalPlayer player = mc.player;
        ClientLevel level = mc.level;
        if (player == null || level == null || !player.isAlive()) {
            stop("no_player");
            return;
        }
        if (InputController.get().isHumanOverriding()) {
            return;
        }

        if (followEntityId >= 0) {
            Entity target = level.getEntity(followEntityId);
            if (target == null || !target.isAlive()) {
                stop("entity_lost");
                return;
            }
            this.targetPos = target.position();
        }

        if (targetPos == null) {
            stop("no_target");
            return;
        }

        if (--ticksRemaining <= 0) {
            stop("timeout");
            return;
        }

        Vec3 pos = player.position();
        double dx = targetPos.x - pos.x;
        double dy = targetPos.y - pos.y;
        double dz = targetPos.z - pos.z;
        double horizDist = Math.sqrt(dx * dx + dz * dz);
        double totalDist = Math.sqrt(dx * dx + dy * dy + dz * dz);

        if (totalDist <= arrivalRange || (horizDist <= arrivalRange && Math.abs(dy) <= 2.0)) {
            stop("arrived");
            return;
        }

        float desiredYaw = (float) (Mth.atan2(dz, dx) * (180.0 / Math.PI)) - 90.0f;
        float desiredPitch = (float) (-(Mth.atan2(dy, Math.max(0.2, horizDist)) * (180.0 / Math.PI)));
        desiredPitch = Mth.clamp(desiredPitch, -45f, 45f);
        InputController.get().setLookTarget(desiredYaw, desiredPitch, 25f);

        // Obstacle & water jump checks
        boolean needJump = false;
        if (player.isInWater() || player.isInLava()) {
            needJump = true;
        } else {
            double rad = Math.toRadians(desiredYaw);
            double fx = -Math.sin(rad);
            double fz = Math.cos(rad);
            BlockPos frontFeet = BlockPos.containing(pos.x + fx * 0.85, pos.y + 0.1, pos.z + fz * 0.85);
            BlockPos frontHead = frontFeet.above();
            BlockState feetState = level.getBlockState(frontFeet);
            BlockState headState = level.getBlockState(frontHead);
            if (feetState.blocksMotion() && !headState.blocksMotion()) {
                needJump = true;
            }
            if (dy > 0.7 && horizDist < 3.0 && player.onGround()) {
                needJump = true;
            }
        }

        // Stuck detection every 15 ticks
        if (lastCheckPos == null) {
            lastCheckPos = pos;
        } else if (InputController.get().getTickCounter() % 15 == 0) {
            if (pos.distanceToSqr(lastCheckPos) < 0.09) {
                stuckTicks += 15;
                unstuckStrafeTicks = 12;
                unstuckStrafeDir = -unstuckStrafeDir;
                needJump = true;
                if (stuckTicks >= 90) {
                    stop("stuck");
                    return;
                }
            } else {
                stuckTicks = 0;
            }
            lastCheckPos = pos;
        }

        float strafe = 0f;
        if (unstuckStrafeTicks > 0) {
            unstuckStrafeTicks--;
            strafe = unstuckStrafeDir * 0.8f;
            needJump = true;
        }

        boolean shouldSprint = sprint && horizDist > 2.8 && player.getFoodData().getFoodLevel() > 6 && !player.isInWater();
        InputController.get().setMovement(1.0f, strafe, needJump, false, shouldSprint, 5);
    }
}
