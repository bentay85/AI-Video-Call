"""Tests for the languages (R-33): sentences and sounds. What the real models
make of them is in test_languages_live.py."""
import pytest

from src import g2p, llm
from src.engine import VOICE_LANGS
from src.engine import lang_in
from src.languages import (LANGUAGES, THEIRS, of_voice, wants_theirs, written, SOUNDS, Reader, asked_for, east_asian, expected,
                           language, meant, named, requested, spoken, untagged, without_voice)
from src.sentences import SentenceSplitter, speakable
from src.visemes import OCULUS_VISEME_BY_PHONEME, visemes_from_timings


def split(text, step=1):
    splitter, out = SentenceSplitter(), []
    for i in range(0, len(text), step):
        out += splitter.feed(text[i:i + step])
    return out, splitter.flush()


@pytest.mark.parametrize("step", [1, 2, 5, 100])
def test_wide_marks_end_a_sentence_without_a_space(step):
    assert split("你好，今天怎么样？我很好！真的吗？！是的。", step) == (
        ["你好，今天怎么样？", "我很好！", "真的吗？！"], ["是的。"])
    assert split("彼は「行こう。」と言った。そして帰った。", step) == (
        ["彼は「行こう。」", "と言った。"], ["そして帰った。"])
    assert split("好。我来了。走吧", step) == (["好。我来了。"], ["走吧"])


def test_other_languages_sentences():
    assert split("Hola, Sra. López. ¿Qué tal? Bien.")[0] == [
        "Hola, Sra. López.", "¿Qué tal?"]
    assert split("Bonjour Mme. Petit ! Ça va ?")[0] == ["Bonjour Mme. Petit !"]
    assert split("मैं ठीक हूँ। आप कैसे हैं?")[0] == ["मैं ठीक हूँ।"]
    assert speakable("**你好**，世界 😀") == "你好，世界"


@pytest.mark.parametrize("text, home, code", [
    ("あ你今年几岁", "en", "zh"),       # as heard, with the "uh"
    ("你有没有吃早餐?", "en", "zh"), ("东京", "ja", ""),
    ("今日は何をしましたか。", "en", "ja"), ("東京都知事選挙は?", "zh", "ja"),
    ("あ、お元気ですか", "en", "ja"), ("आप कैसे हैं?", "en", "hi"),
    ("안녕하세요", "en", "ko"), ("How do I read 你好?", "en", ""),
    ("Hello", "en", ""), ("", "en", ""), ("あ", "en", "")])
def test_the_characters_show_what_the_user_speaks(text, home, code):
    assert spoken(text, home) == code


@pytest.mark.parametrize("text, codes", [
    ("Can you speak in Chinese from now on?", {"zh"}),
    ("Let's switch from French to English.", {"fr", "en"}),
    ("你可以说英文吗?", {"en"}), ("日本語で話してください。", {"ja"}),
    ("¿Hablas inglés o portugués?", {"en", "pt"}), ("Parlons français.", {"fr"}),
    ("Sprich bitte Spanisch.", {"es"}), ("Parliamo in giapponese.", {"ja"}),
    ("What am I showing?", set()), ("我的眼镜什么颜色?", set()),
    ("The chin of an engelsman", set())])
def test_a_language_is_named(text, codes):
    assert named(text) == codes


@pytest.mark.parametrize("heard, reply, before, last, after", [
    ("Speak Chinese from now on.", "[zh] 好的。", "", "en", "zh"),
    ("Speak Chinese from now on.", "[en] Sure. Wait!\n[zh] 好的。", "", "en", "zh"),
    ("What is goodbye in Chinese?", "[en] It is <zh>再见</zh>.", "", "en", ""),
    ("你好吗?", "[zh] 很好。", "", "en", ""),          # follows, was not asked
    ("What am I doing?", "[zh] 你在挥手。", "zh", "en", "zh"),
    ("Speak English again.", "[en] Sure.", "zh", "en", "en"),
    ("Go back, please.", "[en] Sure.", "zh", "en", "zh"),   # not named
    ("Fine.", "[en] Good.", "en", "en", "en"),
    ("What is 猫 in English?", "[en] Cat.", "", "en", ""),
    ("What is 猫 in English?", "[en] Cat.", "", "zh", ""),
    ("猫用中文怎么说?", "[zh] 猫。", "", "zh", ""),
    ("Can you speak English from now on?", "[en] Sure.", "", "en", "en"),
    ("My English is bad.", "[en] It is fine.", "", "en", ""),
    ("Parle français.", "[fr] D'accord.", "", "fr", "fr"),
    ("请用中文回答。", "[zh] 好的。", "", "zh", "zh"),
    ("Speak German.", "[zh] 抱歉，我不会说德语。", "zh", "zh", "zh"),
    ("Now French.", "[fr] D'accord.", "zh", "en", "fr"),
    ("What is cat in French?", "[zh] 是 <fr>chat</fr>。", "zh", "en", "zh"),
    ("说英文吧。", "[en] Sure.", "", "zh", "en"),
    ("What's hello in English?", "[en] Hello.", "ja", "ja", "ja"),
    ("What's a planet? Answer in English.", "[en] A ball.", "ja", "ja", "en"),
    ("Hm.", "", "zh", "en", "zh"), ("Hm.", "No tag.", "zh", "en", "zh")])
def test_what_the_user_asked_for_stays(heard, reply, before, last, after):
    assert asked_for(heard, reply, before, last) == after


@pytest.mark.parametrize("text, code", [
    ("Can you speak English from now on?", "en"), ("Speak Chinese.", "zh"),
    ("Uh, please reply to me in Spanish.", "es"), ("你可以说英文吗？", "en"),
    ("现在说中文", "zh"), ("请用英文回答。", "en"), ("日本語で話してください。", "ja"),
    ("Tu peux parler anglais ?", "en"), ("Parliamo in italiano.", "it"),
    ("Sprich bitte Spanisch.", "es"), ("Let's switch to Hindi.", "hi"),
    ("영어로 말해 줘.", "en"),
    ("My wife speaks Chinese.", ""), ("I speak French.", ""),
    ("Do they speak English in Oslo?", ""), ("How do I say cat in French?", ""),
    ("猫用英文怎么说？", ""), ("我会说英文", ""), ("Don't speak Chinese.", ""),
    ("别说英文", ""), ("Speak German, not English.", ""),
    ("Is Chinese hard?", ""), ("Speak English or French.", ""),
    ("What's a planet? Speak English.", "en"),
    ("What am I doing?", "")])
def test_a_plain_request_for_a_language(text, code):
    assert requested(text) == code


@pytest.mark.parametrize("text, codes", [
    ("I'll continue in Japanese.", {"ja"}), ("Now French.", {"fr"}),
    ("Continuing, continuing Chinese from now on.", {"zh"}),
    ("English!", {"en"}), ("Can we do this in Spanish?", {"es"}),
    ("I would prefer English.", {"en"}), ("Let's try Italian today.", {"it"}),
    ("Back to English please.", {"en"}), ("改成英文吧", {"en"}),
    ("On continue en français ?", {"fr"}), ("日本語でお願いします。", {"ja"}),
    ("I'd like you to use Chinese.", {"zh"}),
    ("In inglese, per favore.", {"en"}),
    ("I'm learning English at the moment.", set()),
    ("I love French food.", set()), ("I want some French food now.", set()),
    ("What is your favourite Chinese dish?", set()),
    ("Let's talk about Italian football.", set()),
    ("My wife is Spanish.", set()), ("我在学英文", set()),
    ("J'aime la cuisine française.", set()),
    ("What's hello in English?", set()),
    ("Uh, hello in Spanish.", set()), ("How about hello in Japanese?", set()),
    ("And good morning in French, please?", set()), ("Say hello in Spanish.", set()),
    ("What about how are you in Italian?", set()),
    ("In Spanish.", {"es"}), ("This in Spanish.", {"es"}), ("Yes, in Spanish.", {"es"}),
    ("Everything in Spanish, please.", {"es"}), ("Now in Spanish.", {"es"}),
    ("A joke in Spanish.", {"es"}), ("Reply in Spanish.", {"es"}),
    ("Let's chat in Spanish.", {"es"})])
def test_a_mention_of_a_language_is_no_wish_for_it(text, codes):
    assert meant(text) == codes


@pytest.mark.parametrize("text, none", [
    ("Speak German, please.", True), ("Kannst du Deutsch sprechen?", True),
    ("说韩语吧。", True), ("Can you talk in Cantonese?", True),
    ("한국어로 말해 줘.", True), ("Parle en russe.", True),
    ("Speak French.", False), ("你好吗?", False),
    ("What do you see?", False)])
def test_a_language_without_a_voice_is_noticed(text, none):
    """A false alarm is harmless: the note says "if the user asks"."""
    assert without_voice(text) == none


@pytest.mark.parametrize("text, asked, home, code", [
    ("What am I doing?", "", "en", "en"), ("Hm.", "", "en", ""), ("What am I doing?", "zh", "en", "zh"),
    ("Speak English again.", "zh", "en", "en"), ("你好吗", "", "en", "zh"),
    ("你好吗", "ja", "en", "ja"), ("What now?", "en", "en", "en"),
    ("你好吗", "en", "en", "en"), ("안녕하세요", "", "en", "en"),
    ("说英文吧", "zh", "en", "en"),
    ("What's hello in English?", "ja", "en", "ja"),
    ("What is goodbye in Chinese?", "ja", "en", "ja"),
    ("What is goodbye in Chinese?", "", "en", "en"),
    ("How do you say it in French?", "zh", "en", "zh"),
    ("What's hello in German?", "zh", "en", "zh"),
    ("Uh, hello in Spanish.", "", "en", "en"),
    ("Uh, hello in Spanish.", "zh", "en", "zh"),
    ("What does it mean? Tell me that in English.", "zh", "en", ""),
    ("猫用英文怎么说？", "", "en", "zh"),
    ("Is English easy?", "zh", "en", "zh"),
    ("I'm learning English at the moment.", "zh", "en", "zh"),
    ("Let's go on in English.", "zh", "en", "")])
def test_the_language_a_reply_has_to_be_in(text, asked, home, code):
    assert expected(text, asked, home) == code


@pytest.mark.parametrize("text", [
    "Reply me in the language I speak.", "Reply to me in the language that I speak.",
    "Can you go back to replying in the language I'm speaking?",
    "Answer in whatever language I speak.", "Just use the same language as me.",
    "Stop speaking Japanese and reply in the language I speak.",
    "Follow the language I use.", "Please reply in my language.",
    "Switch back to the language I am speaking.", "Match my language.",
    "Speak the same language I speak.", "Reply in the language of my question.",
    "用我说的语言回答我。", "我说什么语言你就用什么语言回答", "请用跟我一样的语言",
    "私が話す言語で答えてください。", "私と同じ言語で話して。",
    "Responde en el idioma que yo hable.", "Réponds dans la langue que je parle.",
    "Rispondi nella lingua che parlo.", "Responda no idioma que eu falo.",
    "Antworte in der Sprache, die ich spreche.", "내가 말하는 언어로 대답해 줘."])
def test_back_to_the_language_the_user_speaks(text):
    assert wants_theirs(text)
    assert asked_for(text, "[en] Sure.", "ja", "ja") == THEIRS
    assert expected(text, "ja") == (
        spoken(text) or written(text)).replace("ko", "en").replace("de", "en")


@pytest.mark.parametrize("text", [
    "What language do I speak?", "Do you know the language I speak?",
    "Speak English, whatever language I speak.",
    "Always answer in English, no matter what language I speak in.",
    "Don't reply in the language I speak.", "Speak English from now on.",
    "What is the language in Brazil?", "I love my language class.",
    "不管我说什么语言，都用英文回答。", "我说的是什么语言？", "你会说什么语言？",
    "Reply to me in Japanese.", "What am I doing?"])
def test_that_is_not_asked_for(text):
    assert not wants_theirs(text)


@pytest.mark.parametrize("text, home, code", [
    ("Hello,你好吗?", "zh", "zh"), ("Hello,你好吗?", "en", "zh"),
    ("Hi Jane, 你好吗？", "zh", "zh"), ("OK，那我们开始吧。", "zh", "zh"),
    ("我想学Python，怎么开始？", "en", "zh"), ("Hello、元気ですか？", "ja", "ja"),
    ("Hello, 안녕하세요", "en", "en"),
    ("What is 你好?", "en", "en"), ("What's 你好?", "en", "en"),
    ("What does 生日快乐 mean?", "en", "en"),
    ("How do you say 早上好?", "zh", "en"), ("Hello", "zh", "en")])
def test_a_message_in_two_scripts(text, home, code):
    """The first one was answered in English with a Chinese voice."""
    assert expected(text, "", home) == code


@pytest.mark.parametrize("text, code", [
    ("Do you like music?", "en"), ("Tell me a joke.", "en"),
    ("What does bonjour mean?", "en"), ("Quelle est la plus grande planète ?", "fr"),
    ("Qu'est-ce que tu vois ?", "fr"), ("¿Cuál es el planeta más grande?", "es"),
    ("Qual é o maior planeta?", "pt"), ("Qual è il pianeta più grande?", "it"),
    ("Wie geht es dir heute?", "de"), ("Hoe gaat het met je?", "nl"),
    ("Che cosa mi consigli di vedere a Roma?", "it"), ("Você gosta de música?", "pt"),
    ("Okay.", ""), ("Paris", ""), ("", ""), ("你好", "")])
def test_everyday_words_tell_languages_in_latin_letters(text, code):
    assert written(text) == code


def test_after_that_each_message_counts_until_a_language_is_named():
    assert expected("What is it now?", THEIRS) == "en"
    assert expected("Okay.", THEIRS) == ""
    assert expected("你好吗", THEIRS) == "zh"
    assert expected("Speak French.", THEIRS) == "fr"
    assert asked_for("What now?", "[en] Lunch.", THEIRS, "ja") == THEIRS
    assert asked_for("Speak French.", "[fr] Oui.", THEIRS, "en") == "fr"


def test_the_replies_are_in_the_language():
    assert "write in Japanese," in llm.speech_rules(language("ja").replies)
    assert "write in English," in llm.speech_rules()
    assert language("de").heard == "de" and language("de").replies == "English"
    assert language("xx") is language(None) is LANGUAGES["en"]
    several = llm.speech_rules("French", True)
    assert "use French." in several and "[en]" in several
    assert "[en]" not in llm.speech_rules("French")
    for rules in (several, llm.speech_rules("French")):
        assert llm.SAID_RIGHT in rules, "it does not hear its own voice"
    assert list(SOUNDS) == list(LANGUAGES)
    for entry in LANGUAGES.values():
        assert all(letter in VOICE_LANGS for letter in entry.voices)


@pytest.mark.parametrize("lang, text", [
    ("cmn", "我们在Los Angeles见，三点半好吗？"),
    ("ja", "明日、Los Angelesで会いましょう。牛乳を買って、客が来る。")])
def test_text_becomes_sounds_that_kokoro_and_the_mouth_know(lang, text):
    from kokoro_onnx.config import DEFAULT_VOCAB
    asked = []

    def english(words):
        asked.append(words)
        return "æbk"

    sounds = g2p.sounds(text, lang, english)
    assert asked == ["Los Angeles"] and " æbk " in sounds
    assert len(sounds) > 25
    assert not {c for c in sounds if c not in DEFAULT_VOCAB}
    assert not {c for c in sounds if c not in OCULUS_VISEME_BY_PHONEME}


def test_a_tone_does_not_close_the_mouth():
    class T:
        def __init__(self, phoneme, start, end):
            self.phoneme, self.start, self.end = phoneme, start, end
    spans = visemes_from_timings([T("m", 0, .1), T("a", .1, .2), T("↗", .2, .3)],
                                 OCULUS_VISEME_BY_PHONEME)
    assert spans == [{"v": "PP", "t0": 0, "t1": .1}, {"v": "aa", "t0": .1, "t1": .3}]


@pytest.mark.parametrize("text, shown, parts", [
    ("[en] Good night is <ja>おやすみ</ja> in Japanese, <es>buenas noches</es>.",
     "Good night is おやすみ in Japanese, buenas noches.",
     [("Good night is", "en"), ("おやすみ", "ja"), ("in Japanese,", "en"),
      ("buenas noches.", "es")]),
    ("[fr] Salut ! Ça va ?", "Salut ! Ça va ?", [("Salut ! Ça va ?", "fr")]),
    ("[zh] 用 <en>thank you</en> 。", "用 thank you 。",
     [("用", "zh"), ("thank you 。", "en")]),
    ("No tag at all.", "No tag at all.", [("No tag at all.", "en")]),
    ("[xx] Hi <yy>there</yy>", "Hi there", [("Hi there", "en")]),
    # the script counts more than the tag, or its absence
    ("谢谢 means thanks.", "谢谢 means thanks.",
     [("谢谢", "zh"), ("means thanks.", "en")]),
    ("[fr] さようなら", "さようなら", [("さようなら", "ja")]),
    ("नमस्ते means hello", "नमस्ते means hello",
     [("नमस्ते", "hi"), ("means hello", "en")]),
    ("[zh] 日语的再见是さようなら。", "日语的再见是さようなら。",
     [("日语的再见是", "zh"), ("さようなら。", "ja")]),
    ("[en] <fr>...</fr>", "...", []),
    ("A [1] and 3 < 4", "A [1] and 3 < 4", [("A [1] and 3 < 4", "en")]),
])
def test_tags_divide_a_sentence(text, shown, parts):
    assert untagged(text) == shown
    assert Reader().divide(text) == parts


def test_english_marked_as_another_language_is_read_as_english():
    """All of this reply had a Spanish accent."""
    reader = Reader()
    assert reader.divide("[es] Hello is <es>hola</es> in Spanish.") == [
        ("Hello is", "en"), ("hola", "es"), ("in Spanish.", "en")]
    assert reader.divide("It's one of the most common greetings used every day.") \
        == [("It's one of the most common greetings used every day.", "en")]
    for spanish in ("Hola, ¿cómo estás?", "He was es una canción.", "No, me gusta."):
        assert reader.divide(spanish) == [(spanish, "es")]
    assert reader.divide("Es <en>what is the time</en> y nada más.")[0] == ("Es", "es")
    for code, text in (("fr", "Il y a huit planètes, et la Terre est la troisième."),
                       ("it", "Sono qui per te, che cosa vuoi fare?"),
                       ("pt", "Eu não sei, mas posso procurar.")):
        assert Reader().divide(f"[{code}] {text}") == [(text, code)]


def test_a_reply_goes_on_in_its_language():
    reader = Reader("ja")
    assert reader.divide("今日は東京です。") == [("今日は東京です。", "ja")]
    assert reader.divide("[it] Ciao. <en>Hi</en>")[-1] == ("Hi", "en")
    assert reader.divide("Come stai?") == [("Come stai?", "it")]
    assert Reader("de").divide("Hello") == [("Hello", "en")], "no German voice"
    only = Reader("fr", only=True)
    assert only.divide("[en] Oui <zh>你好</zh>") == [("Oui", "fr"), ("你好", "zh")]
    assert only.divide("[en] Dis <en>hello</en>, puis <zh>ni hao</zh>.") == [
        ("Dis", "fr"), ("hello", "en"), (", puis", "fr"), ("ni hao.", "zh")], \
        "foreign words keep their own sounds"
    assert [of_voice(v) for v in ("bf_emma", "zm_yunxi", "jf_alpha", "", None)] \
        == ["en", "zh", "ja", "en", "en"]
    assert lang_in("en", "bf_emma") == "en-gb"
    assert lang_in("en", "zf_xiaoxiao") == "en-us"
    assert lang_in("fr", "bf_emma") == "fr-fr"


@pytest.mark.parametrize("heard, text, chinese", [
    ("What is hello in Chinese?", "[ja]中国語で「hello」は <ja>你好</ja> です。", ["你好"]),
    ("And thanks?", "[ja]<ja>谢谢</ja>です。", ["谢谢"]),
    ("", "[ja]中国語では「你好」と言います。", ["你好"]),      # not marked at all
    ("What is friend in Chinese?", "[ja]<ja>朋友</ja>です。", ["朋友"]),
    ("", "[ja]中国語で <ja>朋友</ja> です。", ["朋友"]),
    ("What is friend in Chinese?",
     "[ja]中国語で<ja>朋友</ja>、日本語で<ja>友達</ja>です。", ["朋友"]),
    ("What is phone in Japanese?", "[ja]<ja>電話</ja>です。", []),
    ("What is phone in Japanese?", "[en] It is <ja>電話</ja> in Japanese.", []),
    ("Can you say it in Chinese?", "[ja]<ja>食べ物</ja>です。", []),
    ("Tell me about Chinese.", "[ja]中国語は難しいです。", []),
    ("", "[ja]東京の辻さんと働きます。髙い山です。", [])])
def test_a_chinese_word_marked_as_japanese_is_read_as_chinese(heard, text, chinese):
    parts = Reader("en", heard=heard).divide(text)
    assert [words.strip("「」、。 ") for words, c in parts if c == "zh"] == chinese


def test_characters_tell_chinese_from_japanese():
    assert [east_asian(t) for t in ("你好", "こんにちは", "何をしましたか", "Hi")] \
        == ["zh", "ja", "ja", ""]
    assert east_asian("東京", "ja") == "ja"


@pytest.mark.parametrize("step", [1, 3, 100])
def test_a_tag_does_not_hide_the_end_of_a_sentence(step):
    text = "[en] Say <fr>Bonjour !</fr> Then smile. Is 3 < 4? [fr] Oui.[en] Go"
    assert split(text, step) == ([
        "[en] Say <fr>Bonjour !</fr>", "Then smile.", "Is 3 < 4?",
        "[fr] Oui."], ["[en] Go"])


def test_the_sounds_of_each_part_follow_its_language():
    """No "Chinese letter", no name of a language, no space before a comma."""
    from kokoro_onnx.tokenizer import Tokenizer
    from src.engine import Engine
    engine = Engine.__new__(Engine)
    seen = []

    class Kokoro:
        has_timings, tokenizer = True, Tokenizer()

        def _prepare(self, text, *args):
            seen.append(text)
            return None, text, []
    engine.kokoro = Kokoro()
    for text in ("[en] Say <zh>你好</zh>, or <fr>au revoir</fr>.",
                 "[ko] 안녕 world"):
        list(engine.stream(Reader().divide(text), "af_heart"))
    assert seen[0].startswith("sˈeɪ ni") and seen[0].endswith("ʁəvwˈaʁ.")
    assert "lˌɛɾɚ" not in seen[0] and " ," not in seen[0]
    assert "(" not in seen[1] and "wˈɜːld" in seen[1]
