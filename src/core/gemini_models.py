"""Gemini model names, routing pools and project-side quota ceilings."""

FLASH_LITE = "gemini-3.1-flash-lite"
FLASH_LITE_ALTERNATE = "gemini-3.5-flash-lite"
HELIUM = "gemini-helium"
HYDROGEN = "gemini-4-hydrogen"
FLASH_38 = "gemini-3.8-flash"
FLASH_36 = "gemini-3.6-flash"
FLASH_PREVIEW = "gemini-3-flash-preview"
FLASH_25 = "gemini-2.5-flash"
FLASH_25_LITE = "gemini-2.5-flash-lite"
EMBEDDING = "gemini-embedding-2"
EMBEDDING_FALLBACK = "gemini-embedding-001"
DECISION = "gemini-decision-1"
GEMMA_LARGE = "gemma-4-31b-it"
GEMMA_SMALL = "gemma-4-26b-a4b-it"
LYRIA_REALTIME = "lyria-realtime-exp"
TTS_38 = "gemini-3.8-flash-tts"
DISCOVERY_LITE_MODELS = (FLASH_LITE_ALTERNATE, FLASH_LITE)

# Project ceilings, not a statement of the quotas assigned to Google accounts.
MODEL_POOLS = {
    "embed": (EMBEDDING, EMBEDDING_FALLBACK),
    "decide": (DECISION,),
    "workhorse": (FLASH_LITE_ALTERNATE, FLASH_LITE, FLASH_25_LITE),
    "edit_plan": (FLASH_LITE, FLASH_LITE_ALTERNATE),
    "discovery_lite": DISCOVERY_LITE_MODELS,
    "script_default": (FLASH_LITE_ALTERNATE, FLASH_LITE),
    "script_narration": (HELIUM, HYDROGEN, FLASH_38, FLASH_36, FLASH_LITE_ALTERNATE, FLASH_LITE),
    "script": (HELIUM, HYDROGEN, FLASH_38, FLASH_36),
    "code_3d": (HELIUM, HYDROGEN, FLASH_38, FLASH_36, FLASH_LITE_ALTERNATE, FLASH_LITE),
    "patch_small": (GEMMA_LARGE, GEMMA_SMALL),
    "music": (LYRIA_REALTIME,),
    "tts": (TTS_38,),
}
MODEL_BUDGETS = {
    EMBEDDING: (100, 30000, 1000, .6), EMBEDDING_FALLBACK: (100, 30000, 1000, .6),
    DECISION: (200, 50000, 10000, .3),
    FLASH_LITE: (15, 250000, 500, 4.5), FLASH_LITE_ALTERNATE: (15, 250000, 500, 4.5),
    FLASH_25_LITE: (10, 250000, 20, 7),
    HELIUM: (5, 250000, 20, 14),
    HYDROGEN: (5, 250000, 20, 14), FLASH_38: (5, 250000, 20, 14),
    FLASH_36: (5, 250000, 20, 14), FLASH_PREVIEW: (5, 250000, 20, 14),
    FLASH_25: (5, 250000, 20, 14),
    GEMMA_LARGE: (30, 16000, 14400, 2.5), GEMMA_SMALL: (30, 16000, 14400, 2.5),
    LYRIA_REALTIME: (15, 16000, 1500, 4.5),
    TTS_38: (3, 10000, 10, 21.0),
}
if unbudgeted := {model for pool in MODEL_POOLS.values() for model in pool} - MODEL_BUDGETS.keys():
    raise ValueError(f"Missing model budgets: {', '.join(sorted(unbudgeted))}")
MODEL_BLACKLIST = frozenset({
    "genie-4", "gemini-4-neon", "gemini-4-carbon", "gemini-4-argon", "gemini-omni-1.2-flash",
    "gemini-nano-banana-2.1", "nano-banana-2", "gemini-3.1-pro", "gemini-2.5-pro", "gemini-2.5-pro-tts",
    "gemini-2-flash", "gemini-2-flash-lite", "deep-research-pro-preview", "lyria-3-clip", "computer-use-preview",
})
