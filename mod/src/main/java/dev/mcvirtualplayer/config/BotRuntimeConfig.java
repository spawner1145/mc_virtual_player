package dev.mcvirtualplayer.config;

public final class BotRuntimeConfig {
    public static final String MODE_HUMAN_COPILOT = "human_copilot";
    public static final String MODE_LAZY_MCP = "lazy_mcp";
    public static final String MODE_SELF_ITERATE = "self_iterate";

    public static final String POLICY_ASSIST_MERGE = "assist_merge";
    public static final String POLICY_YIELD_ON_HUMAN = "yield_on_human";
    public static final String POLICY_AI_FULL = "ai_full";

    private static final BotRuntimeConfig INSTANCE = new BotRuntimeConfig();

    private final String botId;
    private final String host;
    private final int port;
    private final String orchestratorUrl;
    private final String autoJoinServer;
    private final String autoJoinWorld;

    private volatile String mode;
    private volatile String humanPolicy;
    private volatile long humanYieldMs;
    private volatile boolean preventMouseGrab;
    private volatile boolean backgroundActive;

    private BotRuntimeConfig() {
        this.botId = System.getProperty("mcvp.botId", "bot-1");
        this.host = System.getProperty("mcvp.host", "127.0.0.1");
        this.port = parseInt(System.getProperty("mcvp.port", "25580"), 25580);
        this.orchestratorUrl = System.getProperty("mcvp.orchestratorUrl", "http://127.0.0.1:3800").trim();
        this.autoJoinServer = System.getProperty("mcvp.autoJoin", "").trim();
        this.autoJoinWorld = System.getProperty("mcvp.autoWorld", "").trim();

        String initialMode = normalizeMode(System.getProperty("mcvp.mode", MODE_HUMAN_COPILOT));
        this.mode = initialMode;
        boolean headlessAi = MODE_SELF_ITERATE.equals(initialMode) || MODE_LAZY_MCP.equals(initialMode);
        String defaultPolicy = headlessAi ? POLICY_AI_FULL : POLICY_ASSIST_MERGE;
        this.humanPolicy = normalizePolicy(System.getProperty("mcvp.humanPolicy", defaultPolicy));
        this.humanYieldMs = parseLong(System.getProperty("mcvp.humanYieldMs", "1500"), 1500L);
        String defaultPreventGrab = headlessAi ? "true" : "false";
        this.preventMouseGrab = Boolean.parseBoolean(System.getProperty("mcvp.preventMouseGrab", defaultPreventGrab));
        this.backgroundActive = Boolean.parseBoolean(System.getProperty("mcvp.backgroundActive", "true"));
    }

    public static BotRuntimeConfig get() {
        return INSTANCE;
    }

    private static int parseInt(String raw, int fallback) {
        try {
            return Integer.parseInt(raw.trim());
        } catch (Exception e) {
            return fallback;
        }
    }

    private static long parseLong(String raw, long fallback) {
        try {
            return Long.parseLong(raw.trim());
        } catch (Exception e) {
            return fallback;
        }
    }

    public static String normalizeMode(String m) {
        if (m == null) return MODE_HUMAN_COPILOT;
        String lower = m.trim().toLowerCase();
        if (MODE_SELF_ITERATE.equals(lower) || "autonomous".equals(lower) || "iterate".equals(lower)) {
            return MODE_SELF_ITERATE;
        }
        if (MODE_LAZY_MCP.equals(lower) || "lazy".equals(lower) || "standby".equals(lower) || "passive".equals(lower)) {
            return MODE_LAZY_MCP;
        }
        return MODE_HUMAN_COPILOT;
    }

    public static String normalizePolicy(String p) {
        if (p == null) return POLICY_ASSIST_MERGE;
        String lower = p.trim().toLowerCase();
        if (POLICY_YIELD_ON_HUMAN.equals(lower) || "yield".equals(lower)) return POLICY_YIELD_ON_HUMAN;
        if (POLICY_AI_FULL.equals(lower) || "ai".equals(lower) || "full".equals(lower)) return POLICY_AI_FULL;
        return POLICY_ASSIST_MERGE;
    }

    public String getBotId() { return botId; }
    public String getHost() { return host; }
    public int getPort() { return port; }
    public String getOrchestratorUrl() { return orchestratorUrl; }
    public String getAutoJoinServer() { return autoJoinServer; }
    public String getAutoJoinWorld() { return autoJoinWorld; }

    public String getMode() { return mode; }
    public void setMode(String mode) {
        String normalized = normalizeMode(mode);
        this.mode = normalized;
        if (MODE_SELF_ITERATE.equals(normalized) || MODE_LAZY_MCP.equals(normalized)) {
            this.humanPolicy = POLICY_AI_FULL;
            this.preventMouseGrab = true;
            this.backgroundActive = true;
        } else {
            if (POLICY_AI_FULL.equals(this.humanPolicy)) {
                this.humanPolicy = POLICY_ASSIST_MERGE;
            }
            this.preventMouseGrab = false;
        }
    }

    public String getHumanPolicy() { return humanPolicy; }
    public void setHumanPolicy(String humanPolicy) {
        this.humanPolicy = normalizePolicy(humanPolicy);
    }

    public long getHumanYieldMs() { return humanYieldMs; }
    public void setHumanYieldMs(long humanYieldMs) {
        this.humanYieldMs = Math.max(0L, Math.min(60000L, humanYieldMs));
    }

    public boolean isPreventMouseGrab() { return preventMouseGrab; }
    public void setPreventMouseGrab(boolean preventMouseGrab) {
        this.preventMouseGrab = preventMouseGrab;
    }

    public boolean isBackgroundActive() { return backgroundActive; }
    public void setBackgroundActive(boolean backgroundActive) {
        this.backgroundActive = backgroundActive;
    }
}
