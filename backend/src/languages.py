"""The languages of a conversation (R-33): the one to fall back on (`home`), and the tags with which the LLM says what it writes in: "[en] Good night
is <ja>おやすみ</ja> in Japanese." What is heard and spoken differs where only one of
the two models knows a language."""
from __future__ import annotations

import re
from dataclasses import dataclass

DEFAULT = "en"


@dataclass(frozen=True)
class Language:
    heard: str     # Cohere's code
    replies: str   # what the LLM is told to write in
    voices: str    # first letters of the Kokoro voices that have no accent


# scripts/ui/languages.gd has the same ones, with their names.
LANGUAGES = {
    "en": Language("en", "English", "ab"),
    "zh": Language("zh", "Mandarin Chinese, in simplified characters", "z"),
    "ja": Language("ja", "Japanese", "j"),
    "es": Language("es", "Spanish", "e"),
    "fr": Language("fr", "French", "f"),
    "it": Language("it", "Italian", "i"),
    "pt": Language("pt", "Brazilian Portuguese", "p"),
    "hi": Language("en", "Hindi, in Devanagari", "h"),
    "de": Language("de", "English", "ab"),
    "nl": Language("nl", "English", "ab"),
    "pl": Language("pl", "English", "ab"),
    "el": Language("el", "English", "ab"),
    "ko": Language("ko", "English", "ab"),
    "vi": Language("vi", "English", "ab"),
    "ar": Language("ar", "English", "ab"),
}


def language(code) -> Language:
    """An unknown code is English."""
    return LANGUAGES.get(str(code), LANGUAGES[DEFAULT])


def of_voice(voice: str | None) -> str:
    """The language a Kokoro voice speaks without an accent."""
    first = (voice or "")[:1]
    return next((code for code, one in LANGUAGES.items()
                 if first and first in one.voices), DEFAULT)


# How the text of a language becomes sounds: espeak's code, or one of g2p.LANGS.
# Kokoro was not trained on the last seven, but a word of them in a sentence can
# be understood.
SOUNDS = {
    "en": "en-us", "zh": "cmn", "ja": "ja", "es": "es", "fr": "fr-fr",
    "it": "it", "pt": "pt-br", "hi": "hi", "de": "de", "nl": "nl",
    "pl": "pl", "el": "el", "ko": "ko", "vi": "vi", "ar": "ar",
}

# [en] = the reply goes on in English, <fr>oui</fr> = words of another language
_REPLY_TAG = r"\[([a-z]{2})(?:-[a-z]{2,4})?\]"
_WORD_TAG = r"<(/?)([a-z]{2})(?:-[a-z]{2,4})?>"
_TAG = re.compile(f"{_REPLY_TAG}|{_WORD_TAG}", re.IGNORECASE)
_TAGGED = re.compile(r"<([a-z]{2})(?:-[a-z]{2,4})?>.*?</\1", re.IGNORECASE)
_REPLY_TAGS = re.compile(rf"[ \t]*(?:{_REPLY_TAG}[ \t]*)+", re.IGNORECASE)
_WORD_TAGS = re.compile(r"<[a-z]{2}(?:-[a-z]{2,4})?>[ \t]*"
                        r"|[ \t]*</[a-z]{2}(?:-[a-z]{2,4})?>", re.IGNORECASE)
_NO_SPACE_BEFORE = "\n,.;:!?…，。、！？；："
_KANA = re.compile("[\u3040-\u30ff]")
_HAN = re.compile("[\u3400-\u4dbf\u4e00-\u9fff々]")
# Scripts that only one of the languages is written in
_SCRIPTS = (("hi", "\u0900", "\u097f"), ("ko", "\uac00", "\ud7a3"),
            ("el", "\u0370", "\u03ff"), ("ar", "\u0600", "\u06ff"),
            ("ja", "\u3040", "\u30ff"))
_OWN_SCRIPT = re.compile("[" + "".join(f"{a}-{z}" for _, a, z in _SCRIPTS)
                         + "\u3400-\u4dbf\u4e00-\u9fff々]")
# What spoken() finds, as the LLM is told
NAMES = {"zh": "Chinese", "ja": "Japanese", "hi": "Hindi", "ko": "Korean",
         "el": "Greek", "ar": "Arabic"}
_NOT_LATIN = ("hi", "ko", "el", "ar")


def untagged(text: str) -> str:
    """`text` as it is shown: without the tags."""
    text = _WORD_TAGS.sub("", text)

    def cut(m: re.Match) -> str:
        after = text[m.end():m.end() + 1]
        return "" if text[:m.start()][-1:] in ("", "\n") or not after \
            or after in _NO_SPACE_BEFORE else " "
    return _REPLY_TAGS.sub(cut, text)


def east_asian(text: str, fallback: str = "zh") -> str:
    """"ja", "zh" or "", by the characters. Those that both have are
    `fallback`, unless there is much kana."""
    kana, han = len(_KANA.findall(text)), len(_HAN.findall(text))
    if kana > han:
        return "ja"
    return fallback if han else "ja" if kana else ""


# What speech recognition makes of an "uh" in front of the words
_FILLER = re.compile(r"^(?:[あえうんー]+[\s、,。.]*)+")


_WORD = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)*")
# About how many characters make a word: "Hello, 你好吗?" is mostly Chinese,
# although it has more Latin letters
_PER_WORD = {"zh": 1.5, "ja": 2, "ko": 2.5, "hi": 4, "el": 5, "ar": 4}


def spoken(text: str, home: str = DEFAULT) -> str:
    """The language of what the user said, where the characters show it, else
    "". Only Chinese characters: Chinese, unless the user speaks Japanese. As
    much of both: `home`, if it is one of them."""
    text = _FILLER.sub("", text)
    letters = [ch for ch in text if ch.isalpha()]
    counts = {code: sum(a <= ch <= z for ch in letters)
              for code, a, z in _SCRIPTS}
    han = sum(bool(_HAN.match(ch)) for ch in letters)
    if counts["ja"]:
        counts["ja"] += han
    elif home != "ja":
        counts["zh"] = han
    code = max(counts, key=counts.get)
    if not counts[code]:
        return ""
    # "what's" is two words
    latin = sum(1 + ("'" in word or "’" in word)
                for word in _WORD.findall(_OWN_SCRIPT.sub(" ", text)))
    words = counts[code] / _PER_WORD[code]
    return code if words > latin or words == latin and code == home else ""


# Everyday words that show which language in Latin letters it is; none that two
# of them share
_COMMON = {code: frozenset(words.split()) for code, words in {
    "en": "the is are was were what what's how who why when where which you your "
          "i i'm i'll i've my it it's he she they we this that these and or not of "
          "to for with about can could would should will did does do don't have "
          "has tell like know think thank thanks please hello yes let's there",
    "fr": "le les est suis êtes sont je tu vous nous il elle qu'est quoi quel "
          "quelle comment pourquoi où quand et ou mais pas une des du dans avec "
          "pour sur mon ton votre ça c'est j'ai merci bonjour salut oui bien fait",
    "es": "el los las es soy eres está estás estoy yo tú usted qué cuál cuándo "
          "cómo dónde quién y pero muy una unos con mi tu puedo puedes tengo "
          "tienes hola gracias sí hay hoy del al gusta",
    "it": "il gli è sono sei sta stai io lei che cosa cos'è quale quando dove "
          "chi perché e ma non molto della nel di mio tuo posso puoi ho hai ciao "
          "grazie sì oggi mi piace",
    "pt": "os as é são sou você vocês eu que qual quando onde quem não muito uma "
          "um com meu seu posso pode tenho tem olá obrigado obrigada sim hoje do "
          "da em isso está gosta gosto",
    "de": "der die das ist sind bin ich du wir sie ihr und oder nicht ein eine "
          "mit für auf wie was wer warum wann wo welche dir mir kann kannst habe "
          "hast hallo danke ja heute",
    "nl": "het een is ben zijn ik jij je wij en of niet met voor op hoe wat "
          "wie waarom wanneer waar welke kan kun heb hebt hallo dank ja vandaag "
          "van"}.items()}
def written(text: str) -> str:
    """The language of words in Latin letters, "" when that is not clear."""
    words = [w.lower().replace("’", "'") for w in _WORD.findall(text)]
    counts = sorted(((sum(w in common for w in words), code)
                     for code, common in _COMMON.items()), reverse=True)
    return counts[0][1] if counts[0][0] > counts[1][0] else ""


# The languages the avatar speaks, as the user may call them in one of those that
# are heard. Beginnings of words, or whole ones where that is too little.
_NAMES = {code: re.compile(rf"\b(?:{latin})|{others}", re.IGNORECASE)
          for code, latin, others in (
    ("en", r"english|ingl[eé]s|inglês|anglais|englisch|engels\b|angielsk"
           "|tiếng anh", "αγγλικ|英语|英文|英語|영어|अंग्रेज|अंग्रेज़|إنجليزي|انجليزي"),
    ("zh", "chinese|mandarin|chino\\b|cinese|chinois|chin[eê]s|chińsk|chinees"
           "|tiếng trung", "κιν[εέ]ζικ|中文|汉语|漢語|普通话|普通話|国语|华语"
           "|中国語|중국어|चीनी|صيني"),
    ("ja", "japanese|japon|giappones|japanisch|japans\\b|japońsk|tiếng nhật",
           "ιαπων|日语|日文|日語|日本語|일본어|जापानी|ياباني"),
    ("es", "spanish|español|espanol|espagnol|spagnol|espanhol|spanisch|spaans"
           "|hiszpańsk|tiếng tây ban nha",
           "ισπανικ|西班牙语|西语|スペイン語|스페인어|स्पेनिश|स्पैनिश|[إا]سباني"),
    ("fr", "french|franc[eé]s|français|francais|französisch|frans\\b|francusk"
           "|tiếng pháp", "γαλλικ|法语|法文|フランス語|프랑스어|फ़्रेंच|फ्रेंच|فرنسي"),
    ("it", "italian|italien|italiaans|włosk|tiếng ý",
           "ιταλικ|意大利语|イタリア語|이탈리아어|इतालवी|[إا]يطالي"),
    ("pt", "portugu|portugies|portoghes|portugais|portugalsk|tiếng bồ đào nha",
           "πορτογαλικ|葡萄牙语|葡语|ポルトガル語|포르투갈어|पुर्तगाली|برتغالي"),
    ("hi", "hindi", "χίντι|印地语|ヒンディー|힌디|हिंदी|हिन्दी|هندي"))}


def _is_english(text: str, claimed: str) -> bool:
    """Is it clearly English and not the language that it is `claimed` to be?
    English needs two everyday words more."""
    words = [w.lower().replace("’", "'") for w in _WORD.findall(text)]
    english, other = (sum(w in _COMMON.get(code, ()) for w in words)
                      for code in ("en", claimed))
    return english >= other + 2


def named(text: str) -> set[str]:
    """The languages of the avatar that the user's words name."""
    return {code for code, name in _NAMES.items() if name.search(text)}


# Languages that users may ask for and Kokoro does not speak. Not complete: the
# LLM is told which ones it speaks, this only reminds it (R-33).
_NO_VOICE = re.compile(
    r"\b(?:german|alem[aáã]n|alemão|allemand|tedesc|deutsch|duits|niemieck"
    r"|tiếng đức|dutch|holand[eé]s|néerlandais|olandese|niederländ|nederlands"
    r"|polish|polaco|polonais|polacc|polnisch|pools\b|polsk"
    r"|greek|griego|grego\b|grec\b|grecque|greco\b|griechisch|grieks|greck"
    r"|korean|corean|coréen|coreano|koreanisch|koreaans|koreańsk|tiếng hàn"
    r"|vietnam|wietnamsk|tiếng việt|arab"
    r"|russian|ruso\b|russo\b|russe\b|russisch|rosyjsk|ukrain|turkish|türk"
    r"|thai\b|tamil|malay|indonesian|bahasa|cantonese|hokkien|teochew|tagalog"
    r"|filipino|swedish|norwegian|danish|finnish|czech|hungarian|romanian"
    r"|hebrew|persian|farsi|urdu|bengali|punjabi|telugu|swahili|latin\b)"
    "|γερμανικ|ολλανδικ|πολωνικ|ελληνικ|κορεατικ|βιετναμ|αραβικ|ρωσικ"
    "|德语|德文|德語|荷兰语|荷兰文|波兰语|希腊语|韩语|韩文|韓語|越南语|越南文"
    "|阿拉伯语|阿拉伯文|俄语|俄文|泰语|泰文|马来语|马来文|印尼语|泰米尔|粤语"
    "|广东话|廣東話|闽南|福建话|潮州话"
    "|ドイツ語|オランダ語|ポーランド語|ギリシャ語|韓国語|ベトナム語|アラビア語"
    "|ロシア語|タイ語|広東語"
    "|독일어|네덜란드어|폴란드어|그리스어|한국어|베트남어|아랍어|러시아어"
    "|जर्मन|कोरियाई|अरबी|रूसी|ألماني|هولندي|بولندي|يوناني|كوري|فيتنامي"
    "|عربي|روسي", re.IGNORECASE)

# "How do you say it in French?", "What is cat in French?" are about a language ...
_HOW = re.compile(r"\bhow (?:do|would|to|can|should)\b", re.IGNORECASE)
_ABOUT = re.compile(
    r"\bhow (?:do|would|to|can|should)\b.{0,25}\b(?:say|write|spell|pronounce)"
    r"|\bwhat(?:'s| is| does| do)\b.*\b(?:in|mean|call)\b|\bmeans?\b|\bmeaning"
    r"|translat|\bwords? for\b"
    r"|se dice|significa|traduc|como se diz|dit[- ]on|\bon dit|se dit|veut dire"
    r"|tradui|si dice|wie (?:sagt|heißt|heisst)|bedeut|übersetz|zeg je|zegt men"
    r"|beteken|vertaal|się mówi|powiedzieć|znaczy|tłumacz|nói thế nào|nghĩa là"
    r"|\bdịch|λέγεται|πώς λέ|σημαίνει|μετάφρ|μεταφρ"
    "|怎么(?:说|讲|写|读)|怎麼(?:說|講)|什么意思|是什么|翻译|翻譯"
    "|(?:何|なん)(?:と|て)(?:言|い)|どう(?:言|い)|意味|翻訳"
    "|뭐라고|어떻게 말|무슨 뜻|번역|कैसे कह|क्या कह|मतलब|अनुवाद|معنى|ترجم"
    "|كيف (?:أ|ن|ت|ي)?قول", re.IGNORECASE)

# ... but "tell me that in French" is not
_ONCE = re.compile(r"\b(?:tell|explain|repeat|say)\s+(?:(?:me|that|this|it|again)"
                   r"\s+)+in\b", re.IGNORECASE)
_SENTENCE = re.compile(r"[^.!?。！？]+[.!?。！？]*")


# "Uh, hello in Spanish." is about a word, too; "this in Spanish" may be a wish
_A_WORD = re.compile(
    r"^\W*(?:(?:uh|um|er|hm|and|so|or|then|now|well|ok|okay|how about|what about|say"
    r"|tell me|give me)\b\W*)*"
    r"(?!in\b)((?:[^\W\d_]|['’])+(?: (?:[^\W\d_]|['’])+){0,3}) in "
    r"(\w+)(?:\W+(?:please|then|too))?\W*$", re.IGNORECASE)
_NO_WORD = re.compile(
    r"\b(?:a|an|some|this|that|it|again|now|everything|all|both|only|just|yes|no|not"
    r"|me|us|maybe|please|back|more|one|the|rest|same)\b", re.IGNORECASE)


def _about_a_word(sentence: str) -> bool:
    found = _A_WORD.match(sentence)
    return bool(found and named(found[2]) and not _NO_WORD.search(found[1])
                and not _ASK.search(found[1]) and not _WANT.search(found[1]))


def _not_about(text: str) -> str:
    """`text` without the questions about a language."""
    return "".join(one for one in _SENTENCE.findall(text)
                   if not _about_a_word(one)
                   and (_ONCE.search(one) and not _HOW.search(one)
                        or not _ABOUT.search(one)))


# "Speak French" is a request, also when the talk is in French already
_ASK = re.compile(
    r"\b(?:speak|talk|repl|answer|respon|switch|chang|continu|chat|convers|stay"
    r"|stick|keep|from now on|habl|contest|cambi|sig(?:ue|amos)|de ahora en"
    r"|fal[ae]|mud[ea]|parl|répon|repon|pass(?:e|ons|a|iamo)\b|désormais|rispond"
    r"|spr[ei]ch|rede|antwort|wechs|spre?ek|praat|antwoord|mów|rozmawia|odpowi"
    r"|nói|trả lời|chuyển|μίλ|μιλ|απάντ|απαντ)"
    "|说|說|讲|講|聊|回答|回复|回覆|交流|切换|换成|改用|話し|話そ|話せ|しゃべ|答え"
    "|말해|말하|대답|얘기|बोल|जवाब|बात कर|تحدث|تكلم|احك|أجب", re.IGNORECASE)


# Other words of someone who wants a language, next to those of _ASK
_WANT = re.compile(
    r"\b(?:use|using|try|prefer|want|would like|i'd like|let['’]?s|please|back to"
    r"|can we|could we|shall we|then|again|instead|now"
    r"|s'il (?:te|vous) pla[iî]t|veux|voudrais|maintenant|por favor|quiero|ahora"
    r"|quero|agora|per favore|voglio|adesso|bitte|möchte|jetzt|alsjeblieft|graag"
    r"|proszę|chcę|teraz|bây giờ|τώρα|παρακαλώ|θέλω)\b"
    "|用|吧|请|請|想|继续|繼續|现在|お願い|ください|続け|에서|로|में|कृपया|من فضلك",
    re.IGNORECASE)
_IN = r"\b(?:in|en|em|auf|op|po|bằng|to|into|σε|στα)\s+"
# "English breakfast", but not "English from now on"
_THING = (r"(?:\w*)[ ]+(?!(?:please|from|now|again|with|to|too|instead|for|and|or|then|only"
          r"|if|when|is|because|so|but|today|language|as|at|this|until|all|better"
          r"|right|by|on|in|the|me|okay|ok)\b)[a-z]+")


def meant(text: str) -> set[str]:
    """Those `named` that the user may want to be spoken to in: not the one of
    "What's hello in English?", "I'm learning English" or "French food"."""
    text = _not_about(text)
    asks = _ASK.search(text) or _WANT.search(text)
    return {code for code in named(text)
            if (asks or re.search(rf"{_IN}(?:{_NAMES[code].pattern})"
                                  rf"|^\W*(?:{_NAMES[code].pattern})\w*\W*$",
                                  text, re.IGNORECASE))
            and any(not re.match(_THING, text[m.end():], re.IGNORECASE)
                    or not m[0].isascii() or not _ENGLISH.search(text)
                    for m in _NAMES[code].finditer(text))}


# Words that show that a sentence is English
_ENGLISH = re.compile(r"\b(?:i|you|the|a|is|are|what|your|my|we|let's|about|some|this"
                      r"|please|do|can|speak|in|of)\b", re.IGNORECASE)

# A plain request: such a word close to the name, and nothing that makes it a
# statement, a question about others, or the opposite
_VERB = (r"(?:\b(?:speak|talk|reply|answer|respond|switch|continue|chat|habl"
         r"|respond|contest|fal[ae]|parl|répon|repon|rispond|spr[ei]ch|antwort"
         r"|spre?ek|praat|antwoord|mów|odpowi|nói|trả lời|μίλ|μιλ|απάντ|απαντ)"
         r"|[说說讲講](?![得过過])|回答|回复|切换|换成|改用|話し|話そ|話せ|答え|말해|말하"
         r"|대답|बोल|जवाब|تحدث|تكلم|أجب)")
_NO_REQUEST = re.compile(
    r"\b(?:i|i'm|my|he|she|they|people|who|what|which|why|where|when|how|not"
    r"|don['’]?t|stop|never|je|mon|ma|il|elle|qui|yo|mi|él|ella|quién|no|eu|meu"
    r"|minha|ele|ela|não|io|mio|mia|lui|lei|non|ich|mein|meine|er|sie|nicht|ik"
    r"|mijn|hij|zij|niet|nie|không|tôi)\b"
    "|我(?!们|們)|他|她|别|別|不要|不用|谁|誰|哪|私|彼|나는|저는|मैं|أنا", re.IGNORECASE)


# What the user "asked for" when it is the language they speak themselves
THEIRS = "theirs"
# "Reply to me in the language I speak"
_THEIRS = re.compile(
    r"\b(?:in|into|to|use|using|speak|match|follow|mirror|with)\s+"
    r"(?:(?:the|whatever|whichever|what|which|any|same|exact)\s+){1,3}language\s+"
    r"(?:(?:that|which|as)\s+)?(?:i|i['’]?m|i['’]ve|me|mine|my)\b"
    r"|\b(?:in|to|use|match|follow|mirror)\s+my\s+(?:own\s+)?language\b"
    r"|\b(?:in|to|use|match|follow)\s+the\s+language\s+of\s+my\b"
    r"|\bsame\s+language\s+(?:as|that|i)\b"
    r"|\b(?:en|al|el)\s+(?:el\s+)?(?:mismo\s+)?idioma\s+(?:en\s+)?(?:el\s+)?que\s+(?:yo\s+)?"
    r"(?:hable|hablo|uso|use|te hablo)|\ben mi (?:propio )?idioma|mismo idioma que yo"
    r"|\bdans la (?:même )?langue (?:que|dans laquelle|où) je|\bdans ma langue"
    r"|même langue que moi"
    r"|\bnella (?:stessa )?lingua (?:che|in cui) (?:io )?(?:parlo|uso|ti parlo)"
    r"|\bnella mia lingua|stessa lingua (?:che|mia)"
    r"|\bn[oa] (?:mesm[oa] )?(?:idioma|língua) (?:em )?que (?:eu )?(?:falo|uso|falar|estou)"
    r"|\bna minha língua|\bno meu idioma"
    r"|\bin der (?:gleichen |selben )?sprache,? (?:die|in der|wie) ich"
    r"|\bin meiner sprache|\bin de(?:zelfde)? taal (?:die|waarin|als) ik"
    r"|\bin mijn taal|w języku,? (?:którym|w którym) mówię|w moim języku"
    "|στη γλώσσα (?:που|μου)"
    "|用我(?:现在|正在)?(?:所)?(?:说|讲|用|使用)?的(?:那种|那個|同一种)?(?:语言|語言|话)"
    "|我(?:说|讲|用)(?:什么|哪种|啥)(?:语言|话)?.{0,3}你?就"
    "|(?:和|跟|与)我(?:说的|讲的|用的)?(?:一样|相同|同样|同一种)的?(?:语言|話|话)"
    "|(?:私|僕|俺|わたし|ぼく)(?:が|の)(?:今)?(?:話|使|しゃべ|喋)?[^、。]{0,6}(?:言語|言葉)(?:で|に)"
    "|(?:私|僕|俺)と同じ(?:言語|言葉)"
    "|(?:내가|제가) ?(?:말하|쓰|사용하)는 ?(?:언어|말)로|(?:내|제) 언어로"
    "|मेरी भाषा में|जिस भाषा में मैं|بلغتي|باللغة التي (?:أ|ا)", re.IGNORECASE)
# ... but not "English, no matter what language I speak"
_NOT_THEIRS = re.compile(
    r"\b(?:no matter|regardless|even (?:if|when)|don['’]?t|do not|never|instead of"
    r"|not in|do you (?:know|understand)|peu importe|sin importar|egal|non importa)\b"
    "|不管|无论|無論|不论|别用|不要用|に関わらず|にかかわらず|関係なく", re.IGNORECASE)


def wants_theirs(text: str) -> bool:
    """Does the user ask for replies in the language they speak themselves?"""
    return bool(_THEIRS.search(text)) and not _NOT_THEIRS.search(text)


def requested(text: str) -> str:
    """The language that the words plainly ask the avatar to speak, else ""."""
    refused = without_voice(text)
    text = "".join(one for one in _SENTENCE.findall(_not_about(text))
                   if named(one))
    codes = named(text)
    if len(codes) != 1 or refused \
            or _NO_REQUEST.search(text):
        return ""
    code = codes.pop()
    name = f"(?:{_NAMES[code].pattern})"
    near = re.search(rf"{_VERB}.{{0,24}}?{name}|{name}.{{0,8}}?{_VERB}", text,
                     re.IGNORECASE)
    return code if near else ""


def without_voice(text: str) -> bool:
    """Do the words name a language that the avatar cannot speak?"""
    return bool(_NO_VOICE.search(text))


def reply_language(reply: str) -> str:
    """By the last tag of the reply, "" without one."""
    tags = re.findall(_REPLY_TAG, reply, re.IGNORECASE)
    return tags[-1].lower() if tags else ""


def asked_for(heard: str, reply: str, before: str, last: str = DEFAULT) -> str:
    """The language the user wants to be spoken to in after this turn, "" = in
    theirs, THEIRS = the same because they said so. `before`: the same before it, `last`: the language of the reply
    before. Whether "in Chinese" was such a request shows the reply."""
    if wants_theirs(heard):
        return THEIRS
    now = reply_language(reply)
    if now not in meant(heard):
        return before
    return now if now != last or _ASK.search(heard) else before


def expected(text: str, asked: str, home: str = DEFAULT) -> str:
    """What the reply to `text` has to be in, "" = that is for the LLM to say:
    a few Latin letters can be many languages, and a language that is named may be
    one that the user asks for."""
    if not wants_theirs(text) and meant(text):
        return requested(text)
    if asked and asked != THEIRS and not wants_theirs(text):
        return asked
    code = spoken(text, home)
    if not code and not (home == "ja" and _HAN.search(text)):
        code = written(text)
    return "en" if code and LANGUAGES[code].replies == "English" else code


_HAN_RUN = re.compile(f"(?:{_HAN.pattern})+")


def _not_japanese(han: str) -> bool:
    """Is one of these characters unknown in Japanese, like those of 你好 and
    谢谢? Its reader has no sound or a wrong one for them."""
    try:
        han.encode("cp932")
    except UnicodeEncodeError:
        return True
    return False


class Reader:
    """Divides the sentences of one reply into the languages they are read in.
    A tag counts on in the next sentences. `only`: the
    conversation keeps to `home`, tags do not count. `heard`: what the user
    said, which tells whether a word is Chinese that is tagged as Japanese."""

    def __init__(self, home: str = DEFAULT, only: bool = False,
                 heard: str = "") -> None:
        self._asked = named(heard)
        self.home = home if home in LANGUAGES else DEFAULT
        if LANGUAGES[self.home].replies == "English":
            self.home = "en"
        self._only = only
        self._reply = self._now = self.home
        self._in_word = False   # between <fr> and </fr>
        self._read_as = ""

    def divide(self, sentence: str) -> list[tuple[str, str]]:
        """-> [(words, code)], [] when there is nothing to say."""
        parts: list[tuple[str, str]] = []
        at = 0
        # Qwen4 at times marks a reply as Spanish and writes it in English
        english = _is_english(_TAG.sub(" ", _TAGGED.sub(" ", sentence)),
                              reply_language(sentence) or self._reply)
        self._read_as = "en" if english else ""
        for tag in _TAG.finditer(sentence):
            parts += self._by_script(sentence[at:tag.start()])
            at = tag.end()
            if self._only and tag[1]:
                continue
            code = (tag[1] or tag[3]).lower()
            if code not in SOUNDS:
                code = self.home
            if tag[3] and not tag[2] and code == "ja" \
                    and self._is_chinese(sentence, at):
                code = "zh"
            if tag[1]:
                self._reply = code
            self._now = self._reply if tag[2] else code
            self._in_word = bool(tag[3]) and not tag[2]
        parts += self._by_script(sentence[at:])
        merged: list[tuple[str, str]] = []
        for words, code in parts:
            if merged and (code == merged[-1][1]
                           or not any(map(str.isalnum, words))):
                merged[-1] = (merged[-1][0] + words, merged[-1][1])
            elif merged and not any(map(str.isalnum, merged[-1][0])):
                merged[-1] = (merged[-1][0] + words, code)
            else:
                merged.append((words, code))
        return [(words.strip(), code) for words, code in merged
                if any(map(str.isalnum, words))]

    def _is_chinese(self, sentence: str, at: int) -> bool:
        """Is the word that starts at `at`, tagged as Japanese, a Chinese one?
        Without kana it can be, and the language named last before it, else in
        the sentence, else by the user, is Chinese."""
        word = sentence[at:].partition("<")[0]
        if _KANA.search(word) or not _HAN.search(word):
            return False
        before = [(m.start(), code) for code in ("zh", "ja")
                  for m in _NAMES[code].finditer(sentence[:at])]
        if before:
            return max(before)[1] == "zh"
        names = named(sentence) & {"zh", "ja"} or self._asked
        return "zh" in names and "ja" not in names

    def _by_script(self, text: str) -> list[tuple[str, str]]:
        """The script wins over the tag: an English voice reads each Chinese
        character as "Chinese letter"."""
        now = self._now
        if self._read_as and not self._in_word and now not in ("zh", "ja"):
            now = self._read_as
        both = now if now in ("zh", "ja") else \
            self.home if self.home in ("zh", "ja") else "zh"
        both = east_asian(text, both)
        latin = now if now not in _NOT_LATIN else \
            self.home if self.home not in _NOT_LATIN else "en"
        chinese = {i for run in _HAN_RUN.finditer(text)
                   if _not_japanese(run[0]) for i in range(*run.span())}
        parts: list[tuple[str, str]] = []
        last = now
        for i, ch in enumerate(text):
            code = last
            if ch.isalpha():
                code = ("zh" if i in chinese else both) if _HAN.match(ch) else next(
                    (c for c, a, z in _SCRIPTS if a <= ch <= z), latin)
            if parts and code == last:
                parts[-1] = (parts[-1][0] + ch, code)
            else:
                parts.append((ch, code))
            last = code
        return parts
