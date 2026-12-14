"""Friendly, English keys for the CapCut effects the tools expose.

pyCapCut's enums are named after CapCut's Chinese (Jianying) effect names and hold
1,000+ transitions. Agents get a short, curated list of stable English keys instead:
easier to prompt, and nothing outside the list can reach a draft. The friendly keys
are the API; the enum members behind them can change without touching any agent.

Fonts and text animations are carried over from LasagnaStack, which round-trips
them through CapCut Desktop 8.5. Of the transitions, only `dissolve` has been
verified in CapCut; the rest come from pyCapCut's catalog.
"""

from typing import Literal

from pycapcut import FontType, TextIntro, TextOutro, TransitionType

FontKey = Literal[
    "bebas_neue",
    "anton",
    "cinzel",
    "oswald",
    "montserrat",
    "poppins",
    "kaushan",
    "brush",
    "amatic",
    "permanent_marker",
    "playfair",
    "nunito",
]
AnimationInKey = Literal["fade_in", "slide_up", "typewriter", "pop", "bounce"]
AnimationOutKey = Literal["fade_out", "slide_down", "blur"]
TransitionKey = Literal[
    "cut",
    "dissolve",
    "white_flash",
    "push_up",
    "push_left",
    "zoom_in",
    "zoom_out",
    "glitch",
    "shake",
]
TextPosition = Literal["top", "center", "bottom"]
CropMode = Literal["center", "left_third", "right_third"]

FONTS: dict[str, FontType] = {
    "bebas_neue": FontType.BebasNeue,
    "anton": FontType.Anton,
    "cinzel": FontType.CINZEL,
    "oswald": FontType.Oswald_ExtraLight,
    "montserrat": FontType.Montserrat,
    "poppins": FontType.Poppins_Bold,
    "kaushan": FontType.KaushanScript,
    "brush": FontType.Brush,
    "amatic": FontType.Amatic_Bold,
    "permanent_marker": FontType.PermanentMarker_Regular,
    "playfair": FontType.PlayfairDisplay_Italic,
    "nunito": FontType.Nunito,
}

ANIMATIONS_IN: dict[str, TextIntro] = {
    "fade_in": TextIntro.渐显,
    "slide_up": TextIntro.向上滑动,
    "typewriter": TextIntro.打字机_I,
    "pop": TextIntro.弹出,
    "bounce": TextIntro.向上弹入,
}

ANIMATIONS_OUT: dict[str, TextOutro] = {
    "fade_out": TextOutro.渐隐,
    "slide_down": TextOutro.向下滑动,
    "blur": TextOutro.模糊,
}

# "cut" is the absence of a transition, so it has no enum member.
TRANSITIONS: dict[str, TransitionType] = {
    "dissolve": TransitionType.叠化,
    "white_flash": TransitionType.White_Flash,
    "push_up": TransitionType.向上,
    "push_left": TransitionType.向左,
    "zoom_in": TransitionType.推近,
    "zoom_out": TransitionType.拉远,
    "glitch": TransitionType.故障,
    "shake": TransitionType.抖动,
}

# transform_y for each text position: CapCut's canvas runs -1 (bottom) to 1 (top).
POSITION_Y: dict[str, float] = {"top": 0.8, "center": 0.0, "bottom": -0.8}


def describe() -> dict[str, object]:
    """Everything an agent may pass as a style key, for the `list_catalog` tool."""
    return {
        "fonts": list(FONTS),
        "animations_in": list(ANIMATIONS_IN),
        "animations_out": list(ANIMATIONS_OUT),
        "transitions": ["cut", *TRANSITIONS],
        "verified_transitions": ["cut", "dissolve"],
        "text_positions": list(POSITION_Y),
        "crop_modes": ["center", "left_third", "right_third"],
        "font_size_range": [4.0, 20.0],
        "border_width_range": [0.0, 100.0],
    }
