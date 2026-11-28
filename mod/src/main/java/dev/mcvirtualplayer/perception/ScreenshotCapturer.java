package dev.mcvirtualplayer.perception;

import com.google.gson.JsonObject;
import com.mojang.blaze3d.platform.NativeImage;
import net.minecraft.client.Minecraft;
import net.minecraft.client.Screenshot;

import java.util.Base64;

public final class ScreenshotCapturer {
    private ScreenshotCapturer() {}

    public static JsonObject capture(Minecraft mc, int maxWidth, int maxHeight) {
        JsonObject res = new JsonObject();
        try (NativeImage full = Screenshot.takeScreenshot(mc.getMainRenderTarget())) {
            int origW = full.getWidth();
            int origH = full.getHeight();
            int targetW = origW;
            int targetH = origH;

            if (maxWidth > 0 && targetW > maxWidth) {
                double ratio = (double) maxWidth / targetW;
                targetW = maxWidth;
                targetH = Math.max(1, (int) Math.round(targetH * ratio));
            }
            if (maxHeight > 0 && targetH > maxHeight) {
                double ratio = (double) maxHeight / targetH;
                targetH = maxHeight;
                targetW = Math.max(1, (int) Math.round(targetW * ratio));
            }

            byte[] pngBytes;
            if (targetW != origW || targetH != origH) {
                try (NativeImage resized = new NativeImage(targetW, targetH, false)) {
                    for (int y = 0; y < targetH; y++) {
                        int sy = Math.min(origH - 1, (int) ((long) y * origH / targetH));
                        for (int x = 0; x < targetW; x++) {
                            int sx = Math.min(origW - 1, (int) ((long) x * origW / targetW));
                            resized.setPixelRGBA(x, y, full.getPixelRGBA(sx, sy));
                        }
                    }
                    pngBytes = resized.asByteArray();
                }
            } else {
                pngBytes = full.asByteArray();
            }

            res.addProperty("ok", true);
            res.addProperty("mimeType", "image/png");
            res.addProperty("width", targetW);
            res.addProperty("height", targetH);
            res.addProperty("originalWidth", origW);
            res.addProperty("originalHeight", origH);
            res.addProperty("byteLength", pngBytes.length);
            res.addProperty("base64", Base64.getEncoder().encodeToString(pngBytes));
            return res;
        } catch (Throwable t) {
            res.addProperty("ok", false);
            res.addProperty("error", t.toString());
            return res;
        }
    }
}
