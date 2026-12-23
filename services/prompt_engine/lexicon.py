"""
MONTA — Prompt Lexicon
========================
Curated vocabulary mapping creator language to controlled values.

Each cue maps a phrase (already normalized: lowercase, space-separated tokens)
to one or more ``(dimension, value, weight)`` signals. Weights are relative
evidence strengths: 1.0 is an explicit, unambiguous mention ("slow"), 0.3–0.6
is suggestive ("epic" hints at dramatic), >1.0 is a precise multi-word phrase
("aggressive cuts").

Brand/reference cues ("nike", "movie trailer") expand into several signals
because a reference implies a whole style.

Production note: this table is data, versioned with ``LEXICON_VERSION``. It is
the deterministic floor under the LLM extractor and the source of span-level
evidence; extend it from the ``corrections``/``missing`` telemetry of real
prompts rather than by intuition.
"""

LEXICON_VERSION = "lexicon.v2"

Signal = tuple[str, str, float]

GENRE, EMOTION, PACE, PLATFORM, COLOR, CAPTION, MUSIC, REFERENCE = (
    "genre", "emotion", "pace", "target_platform", "color_grade", "caption_style", "music_style", "reference_style",
)


def _many(dimension: str, value: str, phrases: dict[str, float]) -> dict[str, list[Signal]]:
    return {p: [(dimension, value, w)] for p, w in phrases.items()}


_TABLES: list[dict[str, list[Signal]]] = [
    # ---------------- genre ----------------
    _many(GENRE, "fitness", {
        "gym": 1.0, "workout": 1.0, "lifting": 1.0, "lift": 0.8, "deadlift": 1.0, "squat": 1.0, "bench press": 1.0,
        "gains": 0.9, "bodybuilding": 1.0, "physique": 1.0, "fitness": 1.0, "crossfit": 1.0, "cardio": 0.8,
        "training": 0.6, "transformation": 0.5, "bulk": 0.7, "calisthenics": 1.0, "powerlifting": 1.0,
    }),
    _many(GENRE, "sports", {
        "sports": 1.0, "sport": 1.0, "football": 1.0, "soccer": 1.0, "basketball": 1.0, "nba": 1.0, "tennis": 1.0,
        "boxing": 0.8, "mma": 1.0, "athlete": 0.9, "match": 0.6, "game day": 1.0, "highlights": 0.6, "stadium": 0.7,
        "race": 0.6, "marathon": 0.9, "skateboarding": 1.0, "surfing": 0.8, "cricket": 1.0,
    }),
    _many(GENRE, "travel", {
        "travel": 1.0, "trip": 1.0, "vacation": 1.0, "holiday": 0.9, "journey": 0.5, "explore": 0.7, "exploring": 0.7,
        "adventure": 0.7, "road trip": 1.2, "roadtrip": 1.2, "beach": 0.6, "backpacking": 1.0, "destination": 0.8, "tour": 0.6,
    }),
    _many(GENRE, "luxury", {
        "luxury": 1.0, "luxurious": 0.8, "yacht": 1.0, "supercar": 1.0, "lambo": 1.0, "penthouse": 1.0, "premium": 0.6,
        "mansion": 1.0, "private jet": 1.2,
    }),
    _many(GENRE, "fashion", {
        "fashion": 1.0, "outfit": 1.0, "outfits": 1.0, "ootd": 1.0, "runway": 1.0, "lookbook": 1.0, "streetwear": 1.0,
        "photoshoot": 0.7, "model": 0.4,
    }),
    _many(GENRE, "lifestyle", {
        "lifestyle": 1.0, "day in my life": 1.4, "day in the life": 1.4, "routine": 0.8, "vlog": 0.8, "daily": 0.5,
        "morning routine": 1.2,
    }),
    _many(GENRE, "business", {
        "business": 1.0, "startup": 1.0, "company": 0.7, "corporate": 1.0, "office": 0.6, "entrepreneur": 1.0,
        "founder": 0.9, "pitch": 0.7, "brand story": 1.0,
    }),
    _many(GENRE, "education", {
        "tutorial": 1.2, "how to": 1.0, "howto": 1.0, "lesson": 1.0, "explain": 0.8, "explainer": 1.0, "learn": 0.6,
        "course": 0.8, "teach": 0.8, "step by step": 1.0, "tips": 0.5, "guide": 0.5,
    }),
    _many(GENRE, "cinematic", {"cinematic": 0.6, "film": 0.5, "movie": 0.5, "filmic": 0.6, "short film": 1.0, "montage": 0.5}),
    _many(GENRE, "documentary", {
        "documentary": 1.2, "docu": 1.0, "behind the scenes": 1.0, "bts": 1.0, "real story": 0.8, "mini doc": 1.2,
    }),
    _many(GENRE, "event", {
        "event": 1.0, "concert": 1.0, "festival": 1.0, "party": 0.9, "conference": 1.0, "gig": 1.0, "birthday": 0.8,
        "graduation": 1.0, "club": 0.5, "recap": 0.6, "aftermovie": 1.2,
    }),
    _many(GENRE, "wedding", {
        "wedding": 1.2, "bride": 1.0, "groom": 1.0, "vows": 1.0, "ceremony": 0.6, "reception": 0.5, "engagement": 0.6,
        "marriage": 0.8, "honeymoon": 0.6,
    }),
    _many(GENRE, "product", {
        "product": 1.0, "unboxing": 1.0, "product launch": 1.4, "launch": 0.6, "promo": 0.6, "review": 0.5,
        "gadget": 0.8, "drop": 0.3, "showcase": 0.5,
    }),
    _many(GENRE, "podcast", {
        "podcast": 1.2, "episode": 0.7, "interview": 0.6, "talking head": 1.0, "conversation": 0.5, "clips from": 0.3,
    }),
    # ---------------- emotion ----------------
    _many(EMOTION, "motivational", {
        "motivation": 1.0, "motivational": 1.0, "motivate": 1.0, "motivating": 1.0, "grind": 0.9, "discipline": 0.9,
        "never give up": 1.3, "hustle": 0.8, "determination": 0.9, "no excuses": 1.1,
    }),
    _many(EMOTION, "inspiring", {
        "inspiring": 1.0, "inspire": 1.0, "inspirational": 1.0, "legendary": 0.6, "greatness": 0.9, "dream": 0.5,
        "hopeful": 0.8,
    }),
    _many(EMOTION, "emotional", {
        "emotional": 1.0, "touching": 1.0, "heartfelt": 1.0, "tearjerker": 1.2, "sad": 0.9, "cry": 0.8, "feels": 0.6,
        "moving": 0.5, "sentimental": 0.9,
    }),
    _many(EMOTION, "intense", {"intense": 1.0, "intensity": 1.0, "raw": 0.7, "gritty": 0.8, "hardcore": 0.9, "brutal": 0.8}),
    _many(EMOTION, "energetic", {
        "energetic": 1.0, "energy": 0.8, "hype": 1.0, "hyped": 1.0, "lit": 0.7, "fire": 0.5, "pumped": 1.0, "upbeat": 0.8,
        "banger": 0.6, "exciting": 0.8,
    }),
    _many(EMOTION, "dramatic", {
        "dramatic": 1.0, "drama": 0.8, "epic": 0.6, "moody": 0.5, "suspense": 1.0, "tension": 0.8, "powerful": 0.5,
    }),
    _many(EMOTION, "luxury", {"classy": 1.0, "elegant": 0.9, "sophisticated": 1.0, "sleek": 0.7, "luxurious": 0.5}),
    _many(EMOTION, "uplifting", {
        "uplifting": 1.0, "happy": 0.8, "happier": 0.9, "happiest": 0.9, "positive": 0.8,
        "feel good": 1.0, "feelgood": 1.0, "cheerful": 1.0, "wholesome": 1.0,
    }),
    _many(EMOTION, "aggressive", {
        "aggressive": 0.7, "savage": 1.0, "beast": 0.8, "beast mode": 1.2, "angry": 0.9, "rage": 1.0, "menacing": 1.0,
    }),
    _many(EMOTION, "calm", {
        "calm": 1.0, "chill": 0.8, "relaxing": 1.0, "relaxed": 0.9, "peaceful": 1.0, "serene": 1.0, "soft": 0.6,
        "gentle": 0.7, "cozy": 0.7, "dreamy": 0.6, "aesthetic": 0.4,
    }),
    _many(EMOTION, "romantic", {"romantic": 1.0, "love": 0.7, "couple": 0.6, "intimate": 0.8, "love story": 1.2}),
    _many(EMOTION, "joyful", {"joyful": 1.0, "fun": 0.8, "playful": 1.0, "joy": 1.0, "celebrate": 0.8, "celebration": 0.6, "excited": 0.6}),
    _many(EMOTION, "nostalgic", {"nostalgic": 1.0, "nostalgia": 1.0, "memories": 0.9, "throwback": 1.0, "remember": 0.5}),
    # ---------------- pace ----------------
    _many(PACE, "slow", {
        "slow": 1.0, "slowly": 1.0, "slow mo": 0.8, "slowmo": 0.8, "slow motion": 0.8, "take its time": 1.0,
        "breathe": 0.5, "calm": 0.4, "chill": 0.3, "gentle": 0.3, "relaxing": 0.3,
        "soft": 0.35, "soft piano": 0.6, "emotional piano": 0.5, "romantic": 0.35,
    }),
    _many(PACE, "medium", {"medium pace": 1.2, "balanced": 0.7, "moderate": 0.9, "steady": 0.8, "normal pace": 1.0}),
    _many(PACE, "fast", {
        "fast": 1.0, "quick": 0.9, "quickly": 0.8, "snappy": 1.0, "rapid": 1.0, "fast paced": 1.3, "fast cuts": 1.3,
        "quick cuts": 1.3, "upbeat": 0.4, "energetic": 0.4, "dynamic": 0.6,
    }),
    _many(PACE, "aggressive", {
        "aggressive cuts": 1.5, "aggressive editing": 1.5, "hard cuts": 1.3, "rapid cuts": 1.4, "hard hitting": 1.1,
        "frantic": 1.0, "cut on every beat": 1.3, "every beat": 0.9, "aggressive": 0.6, "hype": 0.4, "jump cuts": 0.8,
    }),
    # ---------------- platform ----------------
    _many(PLATFORM, "instagram", {"instagram": 1.2, "reel": 1.0, "reels": 1.0, "insta reel": 1.4}),
    _many(PLATFORM, "tiktok", {"tiktok": 1.2, "tik tok": 1.2, "fyp": 0.8}),
    _many(PLATFORM, "youtube_short", {"shorts": 1.0, "youtube short": 1.4, "youtube shorts": 1.4}),
    _many(PLATFORM, "youtube", {"youtube": 0.9, "youtube video": 1.2, "long form": 1.0, "longform": 1.0}),
    _many(PLATFORM, "general", {"website": 1.0, "landing page": 1.0, "presentation": 0.9, "tv": 0.8, "broadcast": 1.0}),
    # ---------------- color ----------------
    _many(COLOR, "dark", {
        "dark": 1.0, "shadowy": 1.0, "shadow-led": 1.0, "dark colors": 1.5, "dark colours": 1.5,
        "dark tones": 1.5, "dark grade": 1.5, "low key": 1.0,
        "gloomy": 0.8, "noir": 0.6, "moody": 0.5,
    }),
    _many(COLOR, "orange_teal", {
        "orange teal": 1.5, "teal orange": 1.5, "orange and teal": 1.5, "teal and orange": 1.5, "hollywood look": 1.0,
        "blockbuster": 0.5,
    }),
    _many(COLOR, "bw", {"black and white": 1.5, "bw": 1.2, "monochrome": 1.3, "grayscale": 1.3, "greyscale": 1.3}),
    _many(COLOR, "vibrant", {"vibrant": 1.2, "colorful": 1.2, "colourful": 1.2, "saturated": 1.0, "bright colors": 1.3, "poppy": 0.9}),
    _many(COLOR, "natural", {"natural colors": 1.3, "natural look": 1.3, "true to life": 1.2, "realistic": 0.7, "no filter": 1.0}),
    _many(COLOR, "vintage", {"vintage": 1.0, "retro": 0.9, "film look": 1.0, "faded": 0.8, "old school": 0.7, "film grain": 0.8}),
    _many(COLOR, "neon", {"neon": 1.2, "cyberpunk": 1.0, "synthwave": 1.0}),
    _many(COLOR, "warm", {"warm": 0.9, "warm tones": 1.3, "golden": 0.8, "golden hour": 1.1, "sunset": 0.4}),
    _many(COLOR, "cool", {"cool tones": 1.3, "cold colors": 1.3, "blue tones": 1.2, "icy": 1.0}),
    _many(COLOR, "high_contrast", {"high contrast": 1.5, "contrasty": 1.2, "punchy": 0.8, "crushed blacks": 1.2}),
    # ---------------- captions ----------------
    _many(CAPTION, "Gymshark", {"gymshark captions": 1.5}),
    _many(CAPTION, "David Goggins", {"stay hard": 1.0}),
    _many(CAPTION, "Cinematic Documentary", {"documentary captions": 1.5, "subtitles": 0.6}),
    {
        p: [(CAPTION, "Motivational", w), (EMOTION, "motivational", 0.6)]
        for p, w in {
            "motivational captions": 1.6, "motivation captions": 1.5, "motivational quotes": 1.5,
            "motivation quotes": 1.4, "motivational text": 1.5,
        }.items()
    },
    _many(CAPTION, "Motivational", {"quotes": 0.6}),
    _many(CAPTION, "Alpha Mindset", {"alpha": 1.0, "sigma": 1.0, "alpha mindset": 1.5}),
    _many(CAPTION, "Minimal", {"minimal captions": 1.5, "minimal text": 1.5, "clean text": 1.2, "minimal": 0.5}),
    _many(CAPTION, "None", {"no captions": 1.6, "no text": 1.5, "without captions": 1.6, "no subtitles": 1.5}),
    # ---------------- music ----------------
    _many(MUSIC, "epic orchestral", {"orchestral": 1.2, "orchestra": 1.0, "epic music": 1.2, "symphonic": 1.0, "hans zimmer": 1.3}),
    _many(MUSIC, "hard trap", {"trap": 1.0, "hard trap": 1.4, "808": 0.9, "heavy bass": 1.1, "bass": 0.5, "drill": 0.9, "phonk": 1.0}),
    _many(MUSIC, "cinematic trailer", {"trailer music": 1.4}),
    _many(MUSIC, "emotional piano", {"piano": 1.1, "sad piano": 1.4, "emotional piano": 1.4}),
    _many(MUSIC, "hybrid cinematic", {"hybrid": 0.8, "cinematic music": 1.2, "cinematic beat": 1.2}),
    _many(MUSIC, "sports anthem", {"anthem": 1.0, "rock anthem": 1.3, "rock": 0.6}),
    _many(MUSIC, "lo-fi", {"lofi": 1.3, "lo fi": 1.3}),
    _many(MUSIC, "acoustic", {"acoustic": 1.2, "guitar": 0.8}),
    _many(MUSIC, "electronic", {"edm": 1.2, "electronic": 1.0, "techno": 1.0, "house music": 1.2, "dubstep": 1.0}),
    _many(MUSIC, "ambient", {"ambient": 1.1, "atmospheric": 0.9, "soft music": 1.0}),
]

# Named references imply a whole style.
REFERENCES: dict[str, list[Signal]] = {
    "nike": [(REFERENCE, "nike", 1.2), (GENRE, "sports", 0.8), (GENRE, "fitness", 0.4), (EMOTION, "inspiring", 1.0),
             (EMOTION, "motivational", 0.5), (CAPTION, "Nike", 1.5), (MUSIC, "hybrid cinematic", 0.5)],
    "adidas": [(REFERENCE, "adidas", 1.2), (GENRE, "sports", 0.8), (EMOTION, "inspiring", 0.8), (EMOTION, "energetic", 0.4)],
    "gymshark": [(REFERENCE, "gymshark", 1.2), (GENRE, "fitness", 1.0), (EMOTION, "energetic", 0.8), (CAPTION, "Gymshark", 1.5),
                 (MUSIC, "hard trap", 0.6), (PACE, "fast", 0.5)],
    "apple": [(REFERENCE, "apple", 1.0), (GENRE, "product", 1.0), (EMOTION, "luxury", 0.5), (EMOTION, "calm", 0.4),
              (CAPTION, "Minimal", 1.0), (MUSIC, "electronic", 0.4), (PACE, "medium", 0.4)],
    "red bull": [(REFERENCE, "red bull", 1.2), (GENRE, "sports", 0.9), (EMOTION, "energetic", 1.0), (PACE, "fast", 0.8),
                 (MUSIC, "electronic", 0.5)],
    "redbull": [(REFERENCE, "red bull", 1.2), (GENRE, "sports", 0.9), (EMOTION, "energetic", 1.0), (PACE, "fast", 0.8)],
    "goggins": [(REFERENCE, "goggins", 1.2), (EMOTION, "motivational", 1.0), (EMOTION, "aggressive", 0.6),
                (CAPTION, "David Goggins", 1.5), (GENRE, "fitness", 0.5), (COLOR, "dark", 0.4)],
    "david goggins": [(REFERENCE, "goggins", 1.4), (EMOTION, "motivational", 1.0), (EMOTION, "aggressive", 0.6),
                      (CAPTION, "David Goggins", 1.6), (GENRE, "fitness", 0.5)],
    "movie trailer": [(REFERENCE, "movie trailer", 1.4), (GENRE, "cinematic", 1.1), (EMOTION, "dramatic", 1.0),
                      (MUSIC, "cinematic trailer", 1.3), (PACE, "fast", 0.4)],
    "trailer": [(REFERENCE, "movie trailer", 1.0), (GENRE, "cinematic", 0.9), (EMOTION, "dramatic", 0.8),
                (MUSIC, "cinematic trailer", 1.0)],
    "netflix": [(REFERENCE, "netflix documentary", 1.0), (GENRE, "documentary", 0.9), (EMOTION, "dramatic", 0.5),
                (CAPTION, "Cinematic Documentary", 1.2)],
    "a24": [(REFERENCE, "a24", 1.2), (GENRE, "cinematic", 1.0), (EMOTION, "dramatic", 0.6), (PACE, "slow", 0.6),
            (COLOR, "natural", 0.4)],
    "wes anderson": [(REFERENCE, "wes anderson", 1.3), (GENRE, "cinematic", 0.8), (EMOTION, "joyful", 0.4),
                     (COLOR, "vibrant", 0.7), (PACE, "medium", 0.5)],
    "mrbeast": [(REFERENCE, "mrbeast", 1.2), (GENRE, "lifestyle", 0.5), (EMOTION, "energetic", 1.0), (PACE, "aggressive", 0.8)],
    "mr beast": [(REFERENCE, "mrbeast", 1.2), (GENRE, "lifestyle", 0.5), (EMOTION, "energetic", 1.0), (PACE, "aggressive", 0.8)],
    "rolex": [(REFERENCE, "rolex", 1.2), (GENRE, "luxury", 1.2), (EMOTION, "luxury", 0.8), (PACE, "slow", 0.5), (COLOR, "dark", 0.3)],
    "casey neistat": [(REFERENCE, "casey neistat", 1.3), (GENRE, "lifestyle", 1.0), (EMOTION, "energetic", 0.5), (PACE, "fast", 0.6)],
    "ad": [(REFERENCE, "commercial", 0.5), (GENRE, "product", 0.3), (EMOTION, "inspiring", 0.3)],
    "commercial": [(REFERENCE, "commercial", 0.8), (GENRE, "product", 0.4), (EMOTION, "inspiring", 0.3)],
}


def build_cues() -> dict[str, list[Signal]]:
    cues: dict[str, list[Signal]] = {}
    for table in _TABLES:
        for phrase, signals in table.items():
            cues.setdefault(phrase, []).extend(signals)
    for phrase, signals in REFERENCES.items():
        cues.setdefault(phrase, []).extend(signals)
    return cues


CUES: dict[str, list[Signal]] = build_cues()
MAX_PHRASE_TOKENS = max(len(p.split()) for p in CUES)

# ---------------- structural vocabulary ----------------

SECTION_WORDS: dict[str, str] = {
    **dict.fromkeys(["start", "starts", "starting", "beginning", "begin", "begins", "intro", "opening", "open", "opener", "first"], "start"),
    **dict.fromkeys(["middle", "mid", "midway", "halfway"], "middle"),
    **dict.fromkeys(["end", "ending", "ends", "finale", "outro", "climax", "last", "finish", "final", "closing"], "end"),
}

INTENSIFIERS = {
    "very", "super", "really", "extremely", "huge", "massive", "insanely", "insane", "hella", "mad", "crazy", "ultra",
    "max", "maximum", "big", "full", "totally", "so", "extra",
}
POSTFIX_INTENSIFIERS = {"af", "asf"}
NEGATORS = {"not", "no", "dont", "don't", "never", "without", "avoid", "less", "nothing", "nope", "isnt", "isn't"}
CLAUSE_BREAKERS = {"then", "but", "while", "whereas", "afterwards", "after", "later"}

VAGUE_WORDS = {"cool", "nice", "good", "great", "amazing", "awesome", "something", "anything", "whatever", "better", "best", "sick", "dope"}

SLANG: dict[str, str] = {
    "vid": "video", "vids": "videos", "pls": "please", "plz": "please", "u": "you", "ur": "your", "rn": "right now",
    "gonna": "going to", "wanna": "want to", "kinda": "kind of", "sorta": "sort of", "abt": "about", "cuz": "because",
    "bc": "because", "insta": "instagram", "ig": "instagram", "yt": "youtube", "tt": "tiktok", "vibes": "vibe",
    "lowkey": "", "highkey": "very", "fr": "", "ngl": "", "bruh": "", "tho": "", "bday": "birthday", "goated": "legendary",
    "hyped": "hyped", "slowmo": "slow mo", "mins": "minutes", "min": "minutes", "secs": "seconds", "sec": "seconds",
    "colours": "colors", "colour": "color", "gud": "good", "gr8": "great", "fav": "favorite", "fave": "favorite",
    "b4": "before", "w": "with", "n": "and", "ya": "you", "yall": "you all", "thru": "through",
}

# Common words that must never be "spell-corrected" into lexicon terms.
COMMON_WORDS = set("""
a an the this that these those it its it's i me my mine you your yours we us our they them their he him his she her
make made making feel feels felt like likes then with and or but use using used want wants need needs video videos clip
clips show shows some more much very just also into onto from have has had give gives take takes look looks looking
keep put add over under only each every where when what which while after before about around part parts time times bit
lot lots kind sort type please thanks thank maybe should would could will can cant can't dont won't wont it all any
here there song songs music color colors style edit edits editing cut cuts cutting tone tones mood vibe good great nice
cool best better awesome amazing real something anything everything stuff thing things people person guy guys girl
girls friend friends family day days week year month today next story moment moments scene scenes shot shots footage
frame frames sure fit fits okay yeah yes into onto same other another first second third one two three four five ten
make also super feel mean means move moves moving make want know think love loved life live work works working
upload uploaded these those than such even still well back down side both most many few little long short high low
full part easy hard over again once twice make more some kind else ever never always often sometimes being been be
""".split())

COMPATIBLE_VALUES: dict[str, list[frozenset[str]]] = {
    EMOTION: [
        frozenset({"motivational", "inspiring"}), frozenset({"inspiring", "uplifting"}), frozenset({"energetic", "joyful"}),
        frozenset({"intense", "aggressive"}), frozenset({"dramatic", "intense"}), frozenset({"calm", "romantic"}),
        frozenset({"emotional", "nostalgic"}), frozenset({"emotional", "romantic"}), frozenset({"motivational", "intense"}),
    ],
    PACE: [frozenset({"fast", "aggressive"})],
    GENRE: [frozenset({"fitness", "sports"}), frozenset({"event", "wedding"}), frozenset({"product", "business"}),
            frozenset({"cinematic", "documentary"}), frozenset({"travel", "lifestyle"})],
}

# Pairs of (dimension, value) that contradict each other when both are asked for globally.
SOFT_CONFLICTS: list[tuple[tuple[str, str], tuple[str, str], str]] = [
    ((EMOTION, "calm"), (PACE, "aggressive"), "a calm mood is usually undermined by aggressive cutting"),
    ((EMOTION, "calm"), (PACE, "fast"), "a calm mood usually needs longer shots than fast pacing allows"),
    ((EMOTION, "romantic"), (PACE, "aggressive"), "romantic tone rarely survives aggressive cutting"),
    ((EMOTION, "luxury"), (PACE, "aggressive"), "luxury aesthetics rely on restraint; aggressive cuts cheapen them"),
    ((EMOTION, "emotional"), (MUSIC, "hard trap"), "hard trap tends to overpower an emotional tone"),
    ((EMOTION, "calm"), (MUSIC, "hard trap"), "hard trap contradicts a calm tone"),
    ((COLOR, "bw"), (COLOR, "vibrant"), "black & white cannot also be vibrant"),
]

CLARIFYING_QUESTIONS = {
    GENRE: "What kind of video is this — e.g. fitness, travel, event, product, wedding?",
    EMOTION: "How should viewers feel at the end — motivated, calm, hyped, emotional?",
    PACE: "Should the cuts feel slow and cinematic, or fast and punchy?",
    PLATFORM: "Where will you post it — Instagram, TikTok, YouTube Shorts, or YouTube?",
}


def vocabulary() -> set[str]:
    """Every token spell-correction may map to."""
    vocab: set[str] = set()
    for phrase in CUES:
        vocab.update(phrase.split())
    vocab.update(SECTION_WORDS, INTENSIFIERS, NEGATORS)
    return {w for w in vocab if w.isalpha()}


# ---------------- multilingual (Indian languages) ----------------

# Unicode script ranges -> ISO 639-1 language code
INDIC_SCRIPT_RANGES: tuple[tuple[int, int, str], ...] = (
    (0x0900, 0x097F, "hi"),  # Devanagari (Hindi / Marathi)
    (0x0980, 0x09FF, "bn"),  # Bengali
    (0x0A00, 0x0A7F, "pa"),  # Gurmukhi (Punjabi)
    (0x0A80, 0x0AFF, "gu"),  # Gujarati
    (0x0B80, 0x0BFF, "ta"),  # Tamil
    (0x0C00, 0x0C7F, "te"),  # Telugu
    (0x0C80, 0x0CFF, "kn"),  # Kannada
    (0x0D00, 0x0D7F, "ml"),  # Malayalam
)

# Marathi-specific Devanagari words to disambiguate Marathi from Hindi
MARATHI_SCRIPT_MARKERS: frozenset[str] = frozenset({
    "लग्न", "हळू", "हळूवार", "वेगवान", "जलद", "प्रवास", "भावनिक",
    "आठवणी", "खूप", "नाही", "सुरुवात", "शेवट", "कडक", "झक्कास", "रंगीबेरंगी",
})

# Native Indian scripts + Romanized Indian cues -> normalized English editing cues.
# Carefully curated to avoid colliding with ordinary English words in existing prompts.
INDIC_TRANSLATIONS: dict[str, str] = {
    # --- Wedding ---
    "शादी": "wedding", "विवाह": "wedding", "दुल्हन": "bride", "दूल्हा": "groom",
    "संगीत": "wedding", "मेहंदी": "wedding", "बारात": "wedding",
    "shaadi": "wedding", "shadi": "wedding", "vivah": "wedding",
    "dulhan": "bride", "dulha": "groom", "baraat": "wedding", "sangeet": "wedding", "mehendi": "wedding",
    "పెళ్లి": "wedding", "పెళ్ళి": "wedding", "వివాహం": "wedding", "కళ్యాణం": "wedding",
    "pelli": "wedding", "pelliki": "wedding", "vivaham": "wedding",
    "கல்யாணம்": "wedding", "திருமணம்": "wedding", "kalyanam": "wedding", "thirumanam": "wedding",
    "ಮದುವೆ": "wedding", "maduve": "wedding",
    "കല്യാണം": "wedding", "വിവാഹം": "wedding",
    "लग्न": "wedding", "lagna": "wedding",
    "বিয়ে": "wedding", "বিবাহ": "wedding", "biye": "wedding", "bibaho": "wedding",
    "લગ્ન": "wedding", "lagan": "wedding",
    "ਵਿਆਹ": "wedding", "viyah": "wedding", "vyah": "wedding",

    # --- Pace: Slow ---
    "धीरे": "slow", "धीमा": "slow", "धीमे": "slow",
    "dheere": "slow", "dhire": "slow", "dheema": "slow", "dhime": "slow",
    "మెల్లగా": "slow", "నెమ్మదిగా": "slow", "mellaga": "slow", "melaga": "slow", "nemmadiga": "slow",
    "மெதுவாக": "slow", "methuva": "slow", "medhuva": "slow", "medhuvaga": "slow",
    "ನಿಧಾನ": "slow", "ನಿಧಾನವಾಗಿ": "slow", "nidhana": "slow", "nidhanavagi": "slow",
    "പതുക്കെ": "slow", "pathukke": "slow", "savadhanam": "slow",
    "हळू": "slow", "हळूवार": "slow", "halu": "slow", "haluwar": "slow",
    "ধীরে": "slow", "আস্তে": "slow", "aste": "slow",
    "ધીમે": "slow", "ધીરે": "slow",
    "ਹੌਲੀ": "slow", "hauli": "slow",

    # --- Pace: Fast ---
    "तेज़": "fast", "तेज": "fast", "जल्दी": "fast", "फटाफट": "fast",
    "tez": "fast", "tej": "fast", "jaldi": "fast", "fatafat": "fast", "jhatpat": "fast",
    "వేగంగా": "fast", "వేగం": "fast", "తొందరగా": "fast",
    "veganga": "fast", "vega": "fast", "vegam": "fast", "tondaraga": "fast",
    "வேகமாக": "fast", "வேகம்": "fast", "vegama": "fast", "vegamaga": "fast",
    "ವೇಗವಾಗಿ": "fast", "ವೇಗ": "fast", "vegavagi": "fast",
    "വേഗത്തിൽ": "fast", "വേഗം": "fast", "vegathil": "fast",
    "वेगवान": "fast", "जलद": "fast", "vegvan": "fast", "jalad": "fast",
    "দ্রুত": "fast", "তাড়াতাড়ি": "fast", "druto": "fast", "taratari": "fast",
    "ઝડપી": "fast", "ઝડપથી": "fast", "zadap": "fast", "jhadpi": "fast", "zadapthi": "fast",
    "ਤੇਜ਼": "fast", "ਤੇਜ": "fast",

    # --- Emotion: Emotional ---
    "भावुक": "emotional", "इमोशनल": "emotional", "उदास": "emotional", "bhavuk": "emotional",
    "భావోద్వేగ": "emotional", "భావోద్వేగం": "emotional", "ఎమోషనల్": "emotional",
    "bhavodvega": "emotional", "bhavodvegam": "emotional",
    "உணர்ச்சி": "emotional", "உணர்ச்சிபூர்வமான": "emotional", "unarchi": "emotional",
    "ಭಾವನಾತ್ಮಕ": "emotional", "bhavanatmaka": "emotional",
    "വൈകാരികം": "emotional", "vaikarikam": "emotional",
    "भावनिक": "emotional", "bhavnik": "emotional",
    "আবেগপ্রবণ": "emotional", "আবেগী": "emotional", "abegi": "emotional", "abeg": "emotional",
    "લાગણીશીલ": "emotional", "લાગણી": "emotional", "lagni": "emotional", "lagnishil": "emotional",
    "ਭਾਵੁਕ": "emotional",

    # --- Emotion: Hype / Mass / Energetic ---
    "जोश": "hype", "धमाका": "hype", "धमाकेदार": "hype", "मस्त": "hype", "जबरदस्त": "hype",
    "mass": "hype", "josh": "hype", "dhamaka": "hype", "dhamaaka": "hype", "dhamakedar": "hype",
    "zabardast": "hype", "mast": "hype", "dhasu": "hype", "kadak": "hype", "pataka": "hype",
    "మాస్": "hype", "ఊపు": "hype", "జోష్": "hype", "కిరాక్": "hype", "కేక": "hype",
    "kiraak": "hype", "keka": "hype",
    "மாஸ்": "hype", "செம": "hype", "வெறித்தனம்": "hype",
    "sema": "hype", "thalaiva": "hype", "verithanam": "hype",
    "ಮಾಸ್": "hype", "ಸಖತ್": "hype", "sakath": "hype", "sakkath": "hype",
    "മാസ്സ്": "hype", "പൊളി": "hype", "കിടിലൻ": "hype", "poli": "hype", "kidilan": "hype",
    "कडक": "hype", "झक्कास": "hype", "jhakaas": "hype",
    "দারুণ": "hype", "ফাটাফাটি": "hype", "fatafati": "hype",
    "ધમાકેદાર": "hype", "જોરદાર": "hype", "jordar": "hype",
    "ਧਮਾਕੇਦਾਰ": "hype", "ਬੱਲੇ": "hype", "ਜੋਸ਼": "hype", "balle": "hype", "chakde": "hype",

    # --- Emotion: Romantic ---
    "प्यार": "romantic", "प्रेम": "romantic", "रोमांटिक": "romantic", "इश्क़": "romantic", "मोहब्बत": "romantic",
    "pyar": "romantic", "pyaar": "romantic", "prem": "romantic", "ishq": "romantic", "mohabbat": "romantic",
    "ప్రేమ": "romantic", "ప్రేమగా": "romantic", "రొమాంటిక్": "romantic", "prema": "romantic", "premaga": "romantic",
    "காதல்": "romantic", "ரொமான்டிக்": "romantic", "kadhal": "romantic", "kaadhal": "romantic",
    "ಪ್ರೀತಿ": "romantic", "ಪ್ರೇಮ": "romantic", "preethi": "romantic", "priti": "romantic",
    "പ്രണയം": "romantic", "സ്നേഹം": "romantic", "pranayam": "romantic",
    "ভালোবাসা": "romantic", "প্রেম": "romantic", "bhalobasha": "romantic", "valobasha": "romantic",
    "પ્રેમ": "romantic", "રોમેન્ટિક": "romantic",
    "ਪਿਆਰ": "romantic", "ਇਸ਼ਕ": "romantic",

    # --- Emotion: Calm ---
    "शांत": "calm", "शांति": "calm", "सुकून": "calm",
    "shant": "calm", "shanti": "calm", "sukoon": "calm",
    "ప్రశాంతం": "calm", "ప్రశాంతంగా": "calm", "prashantham": "calm", "prashantam": "calm",
    "அமைதி": "calm", "அமைதியான": "calm", "amaidhi": "calm", "amaithi": "calm",
    "ಶಾಂತ": "calm", "ಶಾಂತಿಯುತ": "calm", "shanta": "calm",
    "ശാന്തം": "calm", "shantham": "calm",
    "শান্ত": "calm", "শান্তি": "calm",
    "શાંત": "calm", "શાંતિ": "calm",
    "ਸ਼ਾਂਤ": "calm", "ਸ਼ਾਂਤੀ": "calm",

    # --- Emotion: Joyful / Celebration ---
    "खुशी": "joyful", "जश्न": "joyful", "मस्ती": "joyful", "उत्सव": "joyful",
    "khushi": "joyful", "jashn": "joyful", "masti": "joyful", "utsav": "joyful",
    "సంతోషం": "joyful", "పండగ": "joyful", "santhosham": "joyful", "santosham": "joyful", "pandaga": "joyful",
    "சந்தோஷம்": "joyful", "மகிழ்ச்சி": "joyful", "திருவிழா": "joyful", "magizhchi": "joyful", "thiruvizha": "joyful",
    "ಸಂತೋಷ": "joyful", "ಹಬ್ಬ": "joyful", "habba": "joyful",
    "സന്തോഷം": "joyful", "ആഘോഷം": "joyful", "aghosham": "joyful",
    "আনন্দ": "joyful", "উৎসব": "joyful", "anondo": "joyful",
    "ખુશી": "joyful", "આનંદ": "joyful", "ઉત્સવ": "joyful",
    "ਖੁਸ਼ੀ": "joyful", "ਜਸ਼ਨ": "joyful",

    # --- Emotion: Nostalgic ---
    "यादें": "nostalgic", "याद": "nostalgic", "पुरानी": "nostalgic",
    "yaadein": "nostalgic", "yaad": "nostalgic", "purani": "nostalgic",
    "జ్ఞాపకాలు": "nostalgic", "జ్ఞాపకం": "nostalgic", "gnapakam": "nostalgic", "gnapakalu": "nostalgic",
    "நினைவுகள்": "nostalgic", "ninaivugal": "nostalgic",
    "ನೆನಪು": "nostalgic", "ನೆನಪುಗಳು": "nostalgic", "nenapu": "nostalgic", "nenapugalu": "nostalgic",
    "ഓർമ്മകൾ": "nostalgic", "ormakal": "nostalgic",
    "आठवणी": "nostalgic", "aathvani": "nostalgic",
    "স্মৃতি": "nostalgic", "smriti": "nostalgic",
    "યાદો": "nostalgic", "yaado": "nostalgic",
    "ਯਾਦਾਂ": "nostalgic", "yaadan": "nostalgic",

    # --- Genre: Travel ---
    "यात्रा": "travel", "सफर": "travel", "घूमना": "travel", "ट्रिप": "travel",
    "yatra": "travel", "safar": "travel", "ghumna": "travel",
    "ప్రయాణం": "travel", "యాత్ర": "travel", "ట్రిప్": "travel", "prayanam": "travel",
    "பயணம்": "travel", "சுற்றுலா": "travel", "payanam": "travel", "sutrula": "travel",
    "ಪ್ರವಾಸ": "travel", "ಪಯಣ": "travel", "pravasa": "travel", "payana": "travel",
    "യാത്ര": "travel", "സഞ്ചാരം": "travel", "yathra": "travel",
    "प्रवास": "travel", "pravas": "travel",
    "ভ্রমণ": "travel", "সফর": "travel", "bhromon": "travel",
    "પ્રવાસ": "travel", "મુસાફરી": "travel", "musafari": "travel",
    "ਯਾਤਰਾ": "travel", "ਸਫ਼ਰ": "travel", "ਸਫਰ": "travel",

    # --- Genre: Fitness / Gym ---
    "व्यायाम": "gym", "जिम": "gym", "कसरत": "gym", "वर्कआउट": "gym", "अखाड़ा": "gym",
    "vyayam": "gym", "kasrat": "gym", "akhada": "gym",
    "వ్యాయామం": "gym", "జిమ్": "gym", "vyayamam": "gym",
    "உடற்பயிற்சி": "gym", "ஜிம்": "gym", "udarpayirchi": "gym",
    "ವ್ಯಾಯಾಮ": "gym", "ಜಿಮ್": "gym",
    "വ്യായാമം": "gym", "ജിം": "gym",
    "ব্যায়াম": "gym", "জিম": "gym", "byayam": "gym",
    "કસરત": "gym", "વ્યાયામ": "gym", "જિમ": "gym",
    "ਕਸਰਤ": "gym", "ਵਰਜਿਸ਼": "gym", "ਜਿਮ": "gym", "varjish": "gym",

    # --- Genre: Cinematic / Film ---
    "सिनेमा": "cinematic", "सिनेमैटिक": "cinematic", "फिल्मी": "cinematic", "फ़िल्मी": "cinematic",
    "సినిమా": "cinematic", "సినిమాటిక్": "cinematic",
    "சினிமா": "cinematic", "சினிமாடிக்": "cinematic",
    "ಸಿನಿಮಾ": "cinematic", "സിനിമ": "cinematic", "সিনেমা": "cinematic",
    "સિનેમા": "cinematic", "ਸਿਨੇਮਾ": "cinematic",
    "cinema": "cinematic", "filmi": "cinematic", "filmy": "cinematic",
    "tollywood": "cinematic", "bollywood": "cinematic", "kollywood": "cinematic",
    "sandalwood": "cinematic", "mollywood": "cinematic",

    # --- Genre: Sports ---
    "खेल": "sports", "क्रिकेट": "cricket", "khel": "sports",
    "ఆట": "sports", "క్రీడ": "sports", "క్రికెట్": "cricket", "aata": "sports", "kreeda": "sports",
    "விளையாட்டு": "sports", "கிரிக்கெட்": "cricket", "vilayattu": "sports",
    "ಆಟ": "sports", "ಕ್ರೀಡೆ": "sports",
    "കളി": "sports", "കായികം": "sports", "kali": "sports",
    "খেলা": "sports", "ক্রিকেট": "cricket", "khela": "sports",
    "રમત": "sports", "ક્રિકેટ": "cricket", "ramat": "sports",
    "ਖੇਡ": "sports", "ਕ੍ਰਿਕਟ": "cricket", "khed": "sports",

    # --- Genre: Event / Birthday ---
    "जन्मदिन": "birthday", "पार्टी": "party", "समारोह": "event", "janamdin": "birthday",
    "పుట్టినరోజు": "birthday", "పార్టీ": "party", "puttinaroju": "birthday",
    "பிறந்தநாள்": "birthday", "பார்ட்டி": "party", "pirandhanaal": "birthday",
    "ಹುಟ್ಟುಹಬ್ಬ": "birthday", "huttuhabba": "birthday",
    "പിറന്നാൾ": "birthday", "pirannal": "birthday",
    "জন্মদিন": "birthday", "jonmodin": "birthday",
    "જન્મદિવસ": "birthday", "janmadivas": "birthday",
    "ਜਨਮਦਿਨ": "birthday",

    # --- Color / Visual ---
    "अंधेरा": "dark", "डार्क": "dark", "andhera": "dark",
    "చీకటి": "dark", "cheekati": "dark",
    "இருள்": "dark", "irul": "dark",
    "ಕತ್ತಲೆ": "dark", "kattale": "dark",
    "रंगीन": "vibrant", "रंगीबेरंगी": "vibrant", "rangin": "vibrant", "rangeen": "vibrant",
    "రంగురంగుల": "vibrant", "வண்ணமயமான": "vibrant", "ಬಣ್ಣಬಣ್ಣದ": "vibrant",
    "सुनहरा": "golden", "गोल्डन": "golden", "sunehra": "golden",

    # --- Platform ---
    "रील": "reel", "रील्स": "reels", "इंस्टाग्राम": "instagram", "इंस्टा": "instagram",
    "यूट्यूब": "youtube", "शॉर्ट्स": "shorts",
    "రీల్": "reel", "రీల్స్": "reels", "ఇన్స్టాగ్రామ్": "instagram", "యూట్యూబ్": "youtube", "షార్ట్స్": "shorts",
    "ரீல்": "reel", "ரீல்ஸ்": "reels", "இன்ஸ்டாகிராம்": "instagram", "யூடியூബ്": "youtube", "ஷார்ட்ஸ்": "shorts",
    "ರೀಲ್": "reel", "ಯೂಟ್ಯೂಬ್": "youtube",
    "റീൽ": "reel", "യൂട്യൂബ്": "youtube",
    "রিল": "reel", "ইউটিউব": "youtube",
    "રીલ": "reel", "યુટ્યુબ": "youtube",
    "ਰੀਲ": "reel", "ਯੂਟਿਊਬ": "youtube",

    # --- Structural modifiers (Intensifiers, Negators, Sections) ---
    "बहुत": "very", "एकदम": "very", "पूरा": "very", "bahut": "very", "bohot": "very", "ekdum": "very",
    "చాలా": "very", "ఫుల్": "very", "chala": "very", "chaala": "very",
    "ரொம்ப": "very", "மிக": "very", "romba": "very",
    "ತುಂಬಾ": "very", "tumba": "very",
    "വളരെ": "very", "valare": "very",
    "खूप": "very", "khoob": "very",
    "খুব": "very", "khub": "very",
    "ખૂબ": "very", "ਬਹੁਤ": "very",
    "नहीं": "not", "मत": "not", "बिना": "not", "nahi": "not", "nahin": "not",
    "వద్దు": "not", "కాదు": "not", "vaddu": "not", "vadu": "not",
    "வேண்டாம்": "not", "vendam": "not",
    "ಬೇಡ": "not", "beda": "not",
    "വേണ്ട": "not", "venda": "not",
    "नाही": "not", "না": "not", "નહીં": "not", "ਨਹੀਂ": "not",
    "शुरू": "start", "शुरुआत": "start", "shuru": "start", "shuruat": "start",
    "మొదట": "start", "modalu": "start", "ஆரம்பம்": "start", "aarambham": "start",
    "ಮೊದಲು": "start", "തുടക്കം": "start", "सुरुवात": "start", "শুরু": "start", "શરૂઆત": "start", "ਸ਼ੁਰੂ": "start",
    "आखिर": "end", "अंत": "end", "aakhri": "end", "antim": "end",
    "చివర": "end", "chivari": "end", "கடைசி": "end", "kadaisi": "end",
    "ಕೊನೆ": "end", "അവസാനം": "end", "शेवट": "end", "শেষ": "end", "અંત": "end", "ਅੰਤ": "end",
}

# Distinctive Romanized Indian words -> BCP-47 Latin-script language tag
INDIC_ROMANIZED_LANG: dict[str, str] = {
    # Hinglish
    "shaadi": "hi-Latn", "shadi": "hi-Latn", "dheere": "hi-Latn", "dhire": "hi-Latn",
    "tez": "hi-Latn", "jaldi": "hi-Latn", "bhavuk": "hi-Latn", "josh": "hi-Latn",
    "dhamaka": "hi-Latn", "dhamakedar": "hi-Latn", "zabardast": "hi-Latn", "pyar": "hi-Latn",
    "pyaar": "hi-Latn", "yaadein": "hi-Latn", "khushi": "hi-Latn", "safar": "hi-Latn",
    "yatra": "hi-Latn", "vyayam": "hi-Latn", "kasrat": "hi-Latn", "bahut": "hi-Latn",
    "bohot": "hi-Latn", "ekdum": "hi-Latn", "nahi": "hi-Latn", "nahin": "hi-Latn",
    "shuru": "hi-Latn", "shuruat": "hi-Latn", "bollywood": "hi-Latn",
    # Tenglish
    "pelli": "te-Latn", "pelliki": "te-Latn", "mellaga": "te-Latn", "melaga": "te-Latn",
    "veganga": "te-Latn", "prayanam": "te-Latn", "kiraak": "te-Latn", "keka": "te-Latn",
    "bhavodvega": "te-Latn", "prashantham": "te-Latn", "santhosham": "te-Latn",
    "gnapakam": "te-Latn", "chala": "te-Latn", "chaala": "te-Latn", "vaddu": "te-Latn",
    "vyayamam": "te-Latn", "puttinaroju": "te-Latn", "tollywood": "te-Latn",
    # Tanglish
    "kalyanam": "ta-Latn", "thirumanam": "ta-Latn", "methuva": "ta-Latn", "medhuva": "ta-Latn",
    "vegama": "ta-Latn", "payanam": "ta-Latn", "unarchi": "ta-Latn", "sema": "ta-Latn",
    "thalaiva": "ta-Latn", "verithanam": "ta-Latn", "kadhal": "ta-Latn", "kaadhal": "ta-Latn",
    "amaidhi": "ta-Latn", "magizhchi": "ta-Latn", "ninaivugal": "ta-Latn", "romba": "ta-Latn",
    "vendam": "ta-Latn", "kollywood": "ta-Latn",
    # Kanglish
    "maduve": "kn-Latn", "nidhana": "kn-Latn", "vegavagi": "kn-Latn", "pravasa": "kn-Latn",
    "sakkath": "kn-Latn", "sakath": "kn-Latn", "tumba": "kn-Latn", "beda": "kn-Latn",
    "nenapu": "kn-Latn", "sandalwood": "kn-Latn",
    # Manglish
    "pathukke": "ml-Latn", "vegathil": "ml-Latn", "yathra": "ml-Latn", "pranayam": "ml-Latn",
    "ormakal": "ml-Latn", "kidilan": "ml-Latn", "poli": "ml-Latn", "valare": "ml-Latn",
    "venda": "ml-Latn", "mollywood": "ml-Latn",
    # Marathi
    "lagna": "mr-Latn", "halu": "mr-Latn", "vegvan": "mr-Latn", "pravas": "mr-Latn",
    "bhavnik": "mr-Latn", "aathvani": "mr-Latn", "jhakaas": "mr-Latn",
    # Bengali
    "biye": "bn-Latn", "druto": "bn-Latn", "bhromon": "bn-Latn", "abegi": "bn-Latn",
    "bhalobasha": "bn-Latn", "fatafati": "bn-Latn", "khub": "bn-Latn",
    # Gujarati
    "zadap": "gu-Latn", "jhadpi": "gu-Latn", "lagni": "gu-Latn", "musafari": "gu-Latn",
    "jordar": "gu-Latn",
    # Punjabi
    "viyah": "pa-Latn", "vyah": "pa-Latn", "hauli": "pa-Latn", "balle": "pa-Latn",
    "chakde": "pa-Latn", "varjish": "pa-Latn",
}
