package dev.mcvirtualplayer;

import dev.mcvirtualplayer.bridge.EmbeddedBridgeServer;
import dev.mcvirtualplayer.config.BotRuntimeConfig;
import dev.mcvirtualplayer.control.ActionExecutor;
import dev.mcvirtualplayer.control.InputController;
import dev.mcvirtualplayer.perception.WorldPerception;
import dev.mcvirtualplayer.script.GroovyEngine;
import net.minecraft.client.Minecraft;
import net.minecraft.client.gui.screens.TitleScreen;
import net.neoforged.api.distmarker.Dist;
import net.neoforged.bus.api.IEventBus;
import net.neoforged.fml.common.Mod;
import net.neoforged.fml.event.lifecycle.FMLClientSetupEvent;
import net.neoforged.neoforge.client.event.ClientChatReceivedEvent;
import net.neoforged.neoforge.client.event.ClientTickEvent;
import net.neoforged.neoforge.common.NeoForge;
import net.neoforged.neoforge.event.GameShuttingDownEvent;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

@Mod(value = McVirtualPlayerMod.MOD_ID, dist = Dist.CLIENT)
public class McVirtualPlayerMod {
    public static final String MOD_ID = "mcvirtualplayer";
    private static final Logger LOGGER = LoggerFactory.getLogger("McVirtualPlayer");

    private final EmbeddedBridgeServer bridgeServer = new EmbeddedBridgeServer();
    private boolean autoJoinTriggered = false;
    private int titleScreenTicks = 0;

    public McVirtualPlayerMod(IEventBus modEventBus) {
        modEventBus.addListener(this::onClientSetup);
        NeoForge.EVENT_BUS.addListener(this::onClientTick);
        NeoForge.EVENT_BUS.addListener(this::onChatReceived);
        NeoForge.EVENT_BUS.addListener(this::onShutdown);

        // Start bridge early so orchestrator sees bot as soon as FML initializes
        bridgeServer.start();
        GroovyEngine.get().warmupAsync();
    }

    private void onClientSetup(FMLClientSetupEvent event) {
        event.enqueueWork(() -> {
            Minecraft mc = Minecraft.getInstance();
            if (mc.options != null) {
                mc.options.pauseOnLostFocus = false;
                mc.options.onboardAccessibility = false;
            }
            mc.updateTitle();
            LOGGER.info("[MCVP] Client setup complete for botId={} on port={}",
                    BotRuntimeConfig.get().getBotId(), BotRuntimeConfig.get().getPort());
        });
    }

    private void onClientTick(ClientTickEvent.Post event) {
        Minecraft mc = Minecraft.getInstance();
        BotRuntimeConfig cfg = BotRuntimeConfig.get();
        if (cfg.isPreventMouseGrab() && mc.mouseHandler != null && mc.mouseHandler.isMouseGrabbed()) {
            mc.mouseHandler.releaseMouse();
        }
        InputController.get().onClientTick(mc);
        GroovyEngine.get().onClientTick(mc, InputController.get().getTickCounter());

        // Handle optional auto-join server or singleplayer world once TitleScreen appears
        if (!autoJoinTriggered && mc.screen instanceof TitleScreen) {
            titleScreenTicks++;
            if (titleScreenTicks >= 20) {
                autoJoinTriggered = true;
                if (!cfg.getAutoJoinServer().isEmpty()) {
                    LOGGER.info("[MCVP] Auto-joining server: {}", cfg.getAutoJoinServer());
                    ActionExecutor.get().connectServer(mc, cfg.getAutoJoinServer(), cfg.getAutoJoinServer());
                } else if (!cfg.getAutoJoinWorld().isEmpty()) {
                    LOGGER.info("[MCVP] Auto-opening singleplayer world: {}", cfg.getAutoJoinWorld());
                    ActionExecutor.get().joinSingleplayer(mc, cfg.getAutoJoinWorld(), false);
                }
            }
        }
    }

    private void onChatReceived(ClientChatReceivedEvent event) {
        String text = event.getMessage().getString();
        WorldPerception.get().recordChat(event.isSystem() ? "system" : "chat", text);
    }

    private void onShutdown(GameShuttingDownEvent event) {
        LOGGER.info("[MCVP] Shutting down bridge server...");
        bridgeServer.stop();
    }
}
