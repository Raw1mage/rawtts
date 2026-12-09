"""Canonical 8-prompt Taiwanese Mandarin voice recording bank (SSOT)."""

from __future__ import annotations

from dataclasses import asdict, dataclass

PROMPT_SET_VERSION = "v1"


@dataclass(frozen=True, slots=True)
class PromptDefinition:
    """Single prompt definition in the canonical recording bank."""

    prompt_id: str
    order: int
    title: str
    style_tag: str
    style_label: str
    phonetic_focus: str
    target_duration_sec: tuple[int, int]
    script: str

    def to_dict(self) -> dict[str, object]:
        """Serialize prompt definition to JSON-ready dict."""
        data = asdict(self)
        data["target_duration_sec"] = list(self.target_duration_sec)
        return data


PROMPT_SET_V1: tuple[PromptDefinition, ...] = (
    PromptDefinition(
        prompt_id="p01_neutral",
        order=1,
        title="基準中性聲線",
        style_tag="neutral",
        style_label="基準中性",
        phonetic_focus="四聲平衡與穩定語速（Zero-Shot 首選基準）",
        target_duration_sec=(6, 10),
        script="大家好，今天天氣晴朗舒爽，非常適合在安靜的室內錄製清晰、自然的人聲基準範本。",
    ),
    PromptDefinition(
        prompt_id="p02_retroflex_sibilant",
        order=2,
        title="捲舌、平舌與前後鼻音",
        style_tag="clear",
        style_label="清晰字正",
        phonetic_focus="ㄓㄔㄕㄖ／ㄗㄘㄙ 與 ㄣ／ㄥ 發音對比",
        target_duration_sec=(6, 10),
        script="四十位工程師在資訊中心整理資料，從清晨持續測試到傍晚，確保系統真正穩定。",
    ),
    PromptDefinition(
        prompt_id="p03_tones_and_numbers",
        order=3,
        title="四聲轉折、輕聲與數字日期",
        style_tag="informative",
        style_label="資訊播報",
        phonetic_focus="日期、數字、小數點、輕聲與台灣「趴」讀音",
        target_duration_sec=(6, 10),
        script="二零二六年三月十五號上午九點半，這份報告的準確率已經從七十八點五趴提升到九十六趴。",
    ),
    PromptDefinition(
        prompt_id="p04_code_switching",
        order=4,
        title="中英夾雜與專有名詞",
        style_tag="tech",
        style_label="技術混讀",
        phonetic_focus="中英文無縫切換與英文縮寫節奏",
        target_duration_sec=(6, 10),
        script="這套 RawTTS 系統支援 API 串接與 PDF 簡報匯出，在 RTX 3090 上幾秒就能完成語音合成。",
    ),
    PromptDefinition(
        prompt_id="p05_presentation",
        order=5,
        title="專業簡報與重點強調語氣",
        style_tag="presentation",
        style_label="專業簡報",
        phonetic_focus="重點強調、句中重音與停頓氣勢",
        target_duration_sec=(6, 10),
        script="各位注意，接下來的三個核心指標，將直接決定我們這一季產品上線的成敗，請務必記住。",
    ),
    PromptDefinition(
        prompt_id="p06_warm_conversational",
        order=6,
        title="溫和親切與自然聊天語氣",
        style_tag="warm",
        style_label="溫和親切",
        phonetic_focus="放鬆語氣、柔和句尾與自然呼吸節奏",
        target_duration_sec=(6, 10),
        script="不用緊張，你可以放慢步調慢慢來，如果有哪個地方覺得不太順，隨時按一下就能重新錄過。",
    ),
    PromptDefinition(
        prompt_id="p07_question_contrast",
        order=7,
        title="疑問、轉折與反問語調",
        style_tag="expressive",
        style_label="疑問轉折",
        phonetic_focus="疑問上揚尾音、轉折對比與關鍵留白",
        target_duration_sec=(6, 10),
        script="你真的以為速度越快就越好嗎？其實不然，真正耐聽的聲音，反而是在關鍵處懂得留白與停頓。",
    ),
    PromptDefinition(
        prompt_id="p08_enthusiastic_summary",
        order=8,
        title="振奮結語與明亮上揚語氣",
        style_tag="energetic",
        style_label="振奮結語",
        phonetic_focus="明亮起音、情緒上揚與結尾收束張力",
        target_duration_sec=(6, 10),
        script="太棒了！經過大家這段時間的努力，全新版本終於正式登場，讓我們一起聽看看成果吧！",
    ),
)

_PROMPT_BY_ID: dict[str, PromptDefinition] = {p.prompt_id: p for p in PROMPT_SET_V1}


def get_prompt_by_id(prompt_id: str) -> PromptDefinition | None:
    """Return canonical prompt definition by prompt_id, or None for custom/unknown."""
    return _PROMPT_BY_ID.get(prompt_id)


def list_prompt_dicts() -> list[dict[str, object]]:
    """Return all canonical prompts in order as JSON-serializable dicts."""
    return [p.to_dict() for p in PROMPT_SET_V1]
