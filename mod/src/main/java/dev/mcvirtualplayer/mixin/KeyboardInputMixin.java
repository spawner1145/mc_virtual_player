package dev.mcvirtualplayer.mixin;

import dev.mcvirtualplayer.control.InputController;
import net.minecraft.client.player.KeyboardInput;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;

@Mixin(KeyboardInput.class)
public abstract class KeyboardInputMixin {
    @Inject(method = "tick", at = @At("TAIL"))
    private void mcvp$afterTick(boolean isSneaking, float sneakingSpeedMultiplier, CallbackInfo ci) {
        InputController.get().applyToKeyboardInput((KeyboardInput) (Object) this, isSneaking, sneakingSpeedMultiplier);
    }
}
