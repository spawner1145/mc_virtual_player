package dev.mcvirtualplayer.perception;

import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import com.mojang.blaze3d.platform.NativeImage;
import dev.mcvirtualplayer.bridge.JsonUtil;
import dev.mcvirtualplayer.config.BotRuntimeConfig;
import net.minecraft.client.Minecraft;
import net.minecraft.client.renderer.texture.DynamicTexture;
import net.minecraft.client.resources.PlayerSkin;
import net.minecraft.resources.ResourceLocation;

import java.io.ByteArrayInputStream;
import java.net.URI;
import java.net.URLEncoder;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

public final class SkinBridge {
    private static final SkinBridge INSTANCE = new SkinBridge();

    private static final class CacheEntry {
        volatile PlayerSkin skin;
        volatile String hash;
        volatile long nextRefreshMs;
    }

    private final Map<String, CacheEntry> cache = new ConcurrentHashMap<>();
    private final Set<String> inflight = ConcurrentHashMap.newKeySet();
    private final HttpClient http = HttpClient.newBuilder()
            .connectTimeout(Duration.ofSeconds(2))
            .build();
    private final ExecutorService executor = Executors.newCachedThreadPool(r -> {
        Thread t = new Thread(r, "mcvp-skin-loader");
        t.setDaemon(true);
        return t;
    });

    private SkinBridge() {}

    public static SkinBridge get() {
        return INSTANCE;
    }

    public PlayerSkin getOverrideSkin(String username, PlayerSkin fallback) {
        if (username == null || username.isBlank()) return null;
        String baseUrl = BotRuntimeConfig.get().getOrchestratorUrl();
        if (baseUrl == null || baseUrl.isBlank()) return null;

        String key = username.trim().toLowerCase(Locale.ROOT);
        CacheEntry entry = cache.computeIfAbsent(key, k -> new CacheEntry());
        long now = System.currentTimeMillis();
        if (now >= entry.nextRefreshMs && inflight.add(key)) {
            entry.nextRefreshMs = now + 20_000L;
            executor.submit(() -> fetchAsync(baseUrl, username.trim(), key, entry, fallback));
        }
        return entry.skin;
    }

    private void fetchAsync(String baseUrl, String username, String key, CacheEntry entry, PlayerSkin fallback) {
        try {
            String encoded = URLEncoder.encode(username, StandardCharsets.UTF_8);
            String metaUrl = baseUrl.replaceAll("/+$", "") + "/api/skins/by-user/" + encoded + ".json";
            HttpRequest metaReq = HttpRequest.newBuilder(URI.create(metaUrl))
                    .timeout(Duration.ofSeconds(3))
                    .GET()
                    .build();
            HttpResponse<String> metaResp = http.send(metaReq, HttpResponse.BodyHandlers.ofString(StandardCharsets.UTF_8));
            if (metaResp.statusCode() != 200) {
                return;
            }
            JsonObject meta = JsonParser.parseString(metaResp.body()).getAsJsonObject();
            if (!JsonUtil.getBoolean(meta, "ok", false)) {
                entry.skin = null;
                entry.hash = null;
                return;
            }
            String hash = JsonUtil.getString(meta, "hash", "");
            String modelStr = JsonUtil.getString(meta, "model", "wide");
            if (hash.equals(entry.hash) && entry.skin != null) {
                return;
            }
            String pngUrl = JsonUtil.getString(meta, "pngUrl",
                    baseUrl.replaceAll("/+$", "") + "/api/skins/by-user/" + encoded + ".png");
            HttpRequest pngReq = HttpRequest.newBuilder(URI.create(pngUrl))
                    .timeout(Duration.ofSeconds(5))
                    .GET()
                    .build();
            HttpResponse<byte[]> pngResp = http.send(pngReq, HttpResponse.BodyHandlers.ofByteArray());
            if (pngResp.statusCode() != 200 || pngResp.body().length == 0) {
                return;
            }

            NativeImage img = NativeImage.read(new ByteArrayInputStream(pngResp.body()));
            PlayerSkin.Model model = "slim".equalsIgnoreCase(modelStr) ? PlayerSkin.Model.SLIM : PlayerSkin.Model.WIDE;
            String safePath = "skins/" + key.replaceAll("[^a-z0-9_.-]", "_") + "_" + hash.replaceAll("[^a-z0-9]", "");
            ResourceLocation texLoc = ResourceLocation.fromNamespaceAndPath("mcvirtualplayer", safePath);

            Minecraft mc = Minecraft.getInstance();
            if (mc != null) {
                mc.execute(() -> {
                    try {
                        DynamicTexture dynTex = new DynamicTexture(img);
                        mc.getTextureManager().register(texLoc, dynTex);
                        ResourceLocation cape = fallback != null ? fallback.capeTexture() : null;
                        ResourceLocation elytra = fallback != null ? fallback.elytraTexture() : null;
                        entry.skin = new PlayerSkin(texLoc, null, cape, elytra, model, true);
                        entry.hash = hash;
                    } catch (Throwable t) {
                        img.close();
                    }
                });
            } else {
                img.close();
            }
        } catch (Throwable ignored) {
        } finally {
            inflight.remove(key);
        }
    }
}
