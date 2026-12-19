"""Conversation logic without audio, models or network: when a phrase ends, the trigger phrase, the stop word."""

import re
from dataclasses import dataclass, field

RATE = 16000
FRAME = 512                      # Silero VAD frame, 32 ms
FRAME_S = FRAME / RATE
# what Whisper writes over silence (subtitle credits in its training data)
JUNK = ("субтитры", "продолжение следует", "редактор субтитров", "спасибо за просмотр")


# how Whisper spells a spoken «Клод»; other cases («Клода», «Клоду») are talk about Claude, not to Claude
NAME = re.compile(r"кло[дт]|клоуд|клауд|claude|cloud|clod")
# a lone «Клод» is often misheard as these. Accepted only as the whole utterance: a mistake costs a beep,
# the microphone then closes by itself
ALONE = re.compile(r"clot|cloth|plot|code|плод|плот|клад|кот")
BEFORE_NAME = {"ну", "так", "эй", "а", "и", "слушай", "привет", "окей", "ок", "о", "э"}


def words(text: str) -> list[str]:
    return re.findall(r"[а-яёa-z0-9]+", text.lower().replace("ё", "е"))


# over noise or distant talk Whisper mixes in writing systems that Russian speech never needs
ALIEN = re.compile(r"[\ufffd\u0590-\u0eff\u1100-\u11ff\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")


def clean(segments: list[str]) -> str:
    """Join what Whisper recognised. It may add a subtitle credit after real words, so only that segment is dropped."""
    text = " ".join(s.strip() for s in segments if not any(j in s.lower() for j in JUNK)).strip()
    return "" if not words(text) or ALIEN.search(text) else text


def after_trigger(text: str) -> str | None:
    """Text after «Клод», or None if the utterance does not start with the name.

    Only a few opening words may come before it («ну», «слушай», «привет»)."""
    found = list(re.finditer(r"[а-яёa-z0-9]+", text.lower()))
    if len(found) == 1 and ALONE.fullmatch(found[0].group()):
        return ""
    if re.match(r"\s*пло[дт],", text, re.I):
        return text.split(",", 1)[1].strip()
    for m in found[:3]:
        if NAME.fullmatch(m.group()):
            return text[m.end():].lstrip(" ,.!?:;—-")
        if m.group() not in BEFORE_NAME:
            return None
    return None


def before_stop_word(text: str) -> str | None:
    """Text before a final «отправляй», or None if the utterance does not end with it."""
    m = re.search(r"[\s,.!?—-]*\bотправля(?:й|и|ю)\b[\s.!?…]*$", text, re.I) or \
        re.fullmatch(r"\s*отправляй[\s.!?…]*", text, re.I)
    return text[:m.start()].strip() if m else None


LINK = re.compile(r"(!?)\[([^\]\n]*)\]\(<?((?:/|~/|file:///)[^)>\n]+)>?\)")


def attachments(text: str) -> tuple[str, list[str]]:
    """Take links to local files out of a reply: the text to show and speak, and the paths to send to the phone."""
    paths = []
    lines = []
    for line in text.split("\n"):
        found = LINK.findall(line)
        paths += [p.removeprefix("file://") for _, _, p in found]
        if found and not words(LINK.sub("", line)):
            continue                                # nothing but files on this line
        lines.append(re.sub(r" +([,.!?])", r"\1", LINK.sub(lambda m: "" if m[1] else m[2], line)).rstrip())
    return "\n".join(lines).strip(), list(dict.fromkeys(paths))


END = re.compile(r"\s*\[\[\s*конец(?: разговора)?\s*\]\]\s*", re.I)


def nothing_to_say(text: str) -> bool:
    """The agent decided to stay silent: an unimportant event, or words that were not meant for it."""
    return bool(re.search(r"\[\[\s*молчу\s*\]\]", text, re.I))


def farewell(text: str) -> tuple[str, bool]:
    """Take the agent's «end of conversation» mark out of a reply."""
    return END.sub("\n", text).strip(), bool(END.search(text))


def sentences(text: str) -> list[str]:
    """Split a reply for speech. Very short sentences are joined to the next one."""
    out: list[str] = []
    for s in re.split(r"(?<=[.!?…])\s+|\n+", text.strip()):
        if not s.strip():
            continue
        if out and len(out[-1]) < 12:
            out[-1] += " " + s.strip()
        else:
            out.append(s.strip())
    return out


@dataclass
class Endpointer:
    """Cut a stream of VAD frames into phrases: a phrase ends after `silence` seconds without speech."""

    silence: float = 1.2
    preroll: int = 10            # frames kept from before the speech started
    min_speech: int = 6          # fewer voiced frames than this is a click or a cough
    max_s: float = 120.0
    frames: list = field(default_factory=list)
    voiced: int = 0
    quiet: int = 0

    def reset(self) -> None:
        self.frames, self.voiced, self.quiet = [], 0, 0

    @property
    def speaking(self) -> bool:
        return self.voiced >= self.min_speech

    def push(self, frame, prob: float):
        """Return the frames of a finished phrase, or None."""
        self.frames.append(frame)
        if prob >= (0.35 if self.voiced else 0.5):
            self.voiced += 1
            self.quiet = 0
        elif not self.voiced:
            self.frames = self.frames[-self.preroll:]
        else:
            self.quiet += 1
            if not self.speaking and self.quiet * FRAME_S > 0.5:
                self.reset()
                return None
        if self.speaking and (self.quiet * FRAME_S >= self.silence or len(self.frames) * FRAME_S >= self.max_s):
            return self.flush()
        return None

    def flush(self):
        out = self.frames if self.speaking else None
        self.reset()
        return out
