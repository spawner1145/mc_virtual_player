package dev.mcvirtualplayer.mixin;

import dev.mcvirtualplayer.control.InputController;
import net.minecraft.client.KeyMapping;
import org.spongepowered.asm.mixin.Final;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Shadow;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;

@Mixin(KeyMapping.class)
public abstract class KeyMappingMixin {
    @Shadow
    @Final
    private String name;

    @Inject(method = "isDown", at = @At("RETURN"), cancellable = true)
    private void mcvp$isDown(CallbackInfoReturnable<Boolean> cir) {
        boolean realDown = cir.getReturnValueZ();
        InputController ctrl = InputController.get();
        if (realDown) {
            ctrl.markHumanInput();
            return;
        }
        if (ctrl.isVirtualKeyDown(this.name)) {
            cir.setReturnValue(true);
        }
    }

    @Inject(method = "consumeClick", at = @At("HEAD"), cancellable = true)
    private void mcvp$consumeClick(CallbackInfoReturnable<Boolean> cir) {
        if (InputController.get().consumeVirtualClick(this.name)) {
            cir.setReturnValue(true);
        }
    }
}
