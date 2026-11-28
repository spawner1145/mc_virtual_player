package dev.mcvirtualplayer.mixin;

import dev.mcvirtualplayer.config.BotRuntimeConfig;
import dev.mcvirtualplayer.control.InputController;
import net.minecraft.client.Minecraft;
import net.minecraft.client.gui.screens.Screen;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Shadow;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;

@Mixin(Minecraft.class)
public abstract class MinecraftMixin {
    @Shadow
    public Screen screen;

    @Inject(method = "createTitle", at = @At("RETURN"), cancellable = true)
    private void mcvp$customTitle(CallbackInfoReturnable<String> cir) {
        BotRuntimeConfig cfg = BotRuntimeConfig.get();
        String modeLabel = switch (cfg.getMode()) {
            case BotRuntimeConfig.MODE_SELF_ITERATE -> "SELF-ITER";
            case BotRuntimeConfig.MODE_LAZY_MCP -> "LAZY-MCP";
            default -> "CO-PILOT";
        };
        cir.setReturnValue("[" + cfg.getBotId() + " :" + cfg.getPort() + " | " + modeLabel + "] " + cir.getReturnValue());
    }

    @Inject(method = "isWindowActive", at = @At("RETURN"), cancellable = true)
    private void mcvp$backgroundActive(CallbackInfoReturnable<Boolean> cir) {
        if (!cir.getReturnValueZ()
                && BotRuntimeConfig.get().isBackgroundActive()
                && this.screen == null
                && InputController.get().hasActiveVirtualControl()) {
            cir.setReturnValue(true);
        }
    }
}
