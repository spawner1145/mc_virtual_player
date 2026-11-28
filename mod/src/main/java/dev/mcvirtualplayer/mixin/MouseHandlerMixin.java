package dev.mcvirtualplayer.mixin;

import dev.mcvirtualplayer.control.InputController;
import net.minecraft.client.Minecraft;
import net.minecraft.client.MouseHandler;
import org.spongepowered.asm.mixin.Final;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Shadow;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;

@Mixin(MouseHandler.class)
public abstract class MouseHandlerMixin {
    @Shadow
    @Final
    private Minecraft minecraft;

    @Shadow
    private boolean mouseGrabbed;

    @Inject(method = "grabMouse", at = @At("HEAD"), cancellable = true)
    private void mcvp$preventGrab(CallbackInfo ci) {
        if (InputController.get().shouldPreventMouseGrab()) {
            ci.cancel();
        }
    }

    @Inject(method = "onMove", at = @At("HEAD"))
    private void mcvp$onMove(long windowPointer, double xpos, double ypos, CallbackInfo ci) {
        if (this.mouseGrabbed && this.minecraft.isWindowActive()) {
            InputController.get().markHumanInput();
        }
    }

    @Inject(method = "onPress", at = @At("HEAD"))
    private void mcvp$onPress(long windowPointer, int button, int action, int mods, CallbackInfo ci) {
        if (this.minecraft.isWindowActive() && action == 1) {
            InputController.get().markHumanInput();
        }
    }
}
