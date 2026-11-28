package dev.mcvirtualplayer.mixin;

import com.mojang.authlib.GameProfile;
import dev.mcvirtualplayer.perception.SkinBridge;
import net.minecraft.client.multiplayer.PlayerInfo;
import net.minecraft.client.resources.PlayerSkin;
import org.spongepowered.asm.mixin.Final;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Shadow;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;

@Mixin(PlayerInfo.class)
public abstract class PlayerInfoMixin {
    @Shadow
    @Final
    private GameProfile profile;

    @Inject(method = "getSkin", at = @At("RETURN"), cancellable = true)
    private void mcvp$overrideSkin(CallbackInfoReturnable<PlayerSkin> cir) {
        if (this.profile == null) return;
        PlayerSkin override = SkinBridge.get().getOverrideSkin(this.profile.getName(), cir.getReturnValue());
        if (override != null) {
            cir.setReturnValue(override);
        }
    }
}
