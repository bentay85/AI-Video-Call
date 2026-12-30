"""Tests for what the voice is given to read (R-43)."""
import pytest

from src.reading import aloud, parts_aloud, unmarked
from src.sentences import speakable


@pytest.mark.parametrize("text, said", [
    ("It looks like it's from mathbootcamps.com.",
     "It looks like it's from mathbootcamps dot com."),
    ("See https://www.bbc.co.uk/news, or en.wikipedia.org!",
     "See bbc dot co dot uk slash news, or en dot wikipedia dot org!"),
    ("Go to https://a-site.org/x/y?id=3&k=2 now.", "Go to a dash site dot org slash x slash y now."),
    ("https://example.com/a/very/long/path/that/nobody/wants/to/hear",
     "example dot com"),
    ("Write to support@example.com.", "Write to support at example dot com."),
    ("I use node.js and godot.exe.", "I use node dot js and godot dot exe."),
    ("Have a look at x.com", "Have a look at x dot com")])
def test_addresses(text, said):
    assert aloud(text, "en") == said


@pytest.mark.parametrize("text", [
    "Version 4.7 is out, e.g. for Mr. Smith at 3.5 percent.",
    "In the U.S. it is 9 p.m. now.", "Well... that is it.", "Yes.No.",
    "It is a good idea, and a half.", "A square has four sides.",
    "What a day!",
    "That is a plus for you.", "It took a day.",
    "I read A Beautiful Mind.", "a b-side", "Use the ax, or an ad.",
    "The bus runs 24/7, pages 10 - 12.", "It is a C sharp.", "He is a to-do kind of person.",
    "Tell me a story."])
def test_other_text_is_left_alone(text):
    assert aloud(text, "en") == text


@pytest.mark.parametrize("text, said", [
    ("So a squared plus b squared equals c squared.",
     "So eh squared plus b squared equals c squared."),
    ("A squared plus b squared.", "eh squared plus b squared."),
    ("Sides labeled a and b as legs and c as the hypotenuse.",
     "Sides labeled eh and b as legs and c as the hypotenuse."),
    ("The side is a plus b.", "The side is eh plus b."),
    ("Four triangles with legs a, b and c.", "Four triangles with legs eh, b and c."),
    ("That is b plus a.", "That is b plus eh."),
    ("Divided by two a, it equals b times a plus c.",
     "Divided by two eh, it equals b times eh plus c."),
    ("Four times half ab plus c squared.", "Four times half eh b plus c squared."),
    ("From point A to point B on the A team.", "From point eh to point B on the eh team."),
    ("a² + b² = c²", "eh squared plus b squared equals c squared"),
    ("3² + 4² = 5².", "3 squared plus 4 squared equals 5 squared."),
    ("(a+b)² = a^2 + 2ab + b^2", "(eh plus b) squared equals eh squared plus 2ab plus b squared"),
    ("10 - 4 = 6", "10 minus 4 equals 6"),
    ("x^4 and x³", "x to the power of 4 and x cubed"),
    ("ax² + bx + c = 0", "eh x squared plus bx plus c equals 0")])
def test_formulas(text, said):
    assert aloud(text, "en") == said


@pytest.mark.parametrize("text, said", [
    ("It is 2:05 PM.", "It is 2 oh 5 PM."), ("At 2:00 PM or 3:00.", "At 2 PM or 3 o'clock."),
    ("It is 1:51 PM.", "It is 1:51 PM."), ("10:30:05", "10:30:05")])
def test_times(text, said):
    assert aloud(text, "en") == said


def test_other_languages():
    assert aloud("Mira khanacademy.org.", "es") == "Mira khanacademy punto org."
    assert aloud("Voy a Madrid a comer, a², a las 2:05.", "es") == \
        "Voy a Madrid a comer, a al cuadrado, a las 2:05."
    assert aloud("去khanacademy.org看看，x²。", "zh") == "去khanacademy 点 org看看，x的平方。"
    assert aloud("Regarde example.com", "fr") == "Regarde example point com"


def test_html_that_slips_through():
    assert aloud(speakable("It is <math>c<sup>2</sup> = 4</math>."), "en") == \
        "It is c squared equals 4."


def test_a_sentence_in_parts():
    """Only at the end of the sentence is an "a" that ends the words a letter."""
    assert parts_aloud([("It is a", "en"), ("château", "fr"), ("by side a", "en")]) == [
        ("It is a", "en"), ("château", "fr"), ("by side eh", "en")]


def test_addresses_and_formulas_are_in_no_language():
    assert unmarked("[en] Try <fr>desmos.com</fr>.") == "[en] Try desmos.com."
    assert unmarked("[en] The derivative of <fr>x</fr> squared is 2<fr>x</fr>.") == \
        "[en] The derivative of x squared is 2x."
    assert unmarked("[en] The side <fr>a + b</fr>.") == "[en] The side a + b."
    for kept in ("[en] And is <es>y</es> in Spanish.", "[en] Say <fr>oui</fr> plus <fr>non</fr>."):
        assert unmarked(kept) == kept


def test_the_voice_says_the_letter():
    """espeak: "eh" is the name of the letter A, "a" is the article."""
    from kokoro_onnx.tokenizer import Tokenizer
    said = Tokenizer().phonemize(aloud("a squared, side a", "en"), "en-us")
    assert said.count("ˈeɪ") == 2 and "ɐ" not in said
