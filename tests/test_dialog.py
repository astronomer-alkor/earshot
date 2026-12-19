import pytest
from dialog import Endpointer, after_trigger, before_stop_word, clean, sentences
from tts_text import speakable


@pytest.mark.parametrize("text,want", [
    ("Клод, какая погода?", "какая погода?"),
    ("Клот. Что там?", "Что там?"),
    ("Ну слушай, Claude, привет", "привет"),
    ("Клауд!", ""),
    ("Клод.", ""),
    ("Plot", ""),
    ("Плод, напомни купить молоко", "напомни купить молоко"),
    ("Кот пришёл", None),
    ("Код не работает", None),
    ("Клади сюда", None),
    ("Клоду это не понравится", None),
    ("Я вчера сказал: Клод, сделай", None),
    ("", None),
])
def test_trigger(text, want):
    assert after_trigger(text) == want


@pytest.mark.parametrize("text,want", [
    ("Запиши идею про наушники. Отправляй.", "Запиши идею про наушники"),
    ("Отправляй!", ""),
    ("Не отправляй пока это письмо", None),
])
def test_stop_word(text, want):
    assert before_stop_word(text) == want


def run(e, probs):
    return [p for i, x in enumerate(probs) if (p := e.push(i, x)) is not None]


def test_phrase_ends_after_silence_and_keeps_preroll():
    got = run(Endpointer(silence=0.32), [0] * 30 + [1] * 20 + [0] * 30)
    assert len(got) == 1 and got[0][0] == 20 and len(got[0]) == 10 + 20 + 10


def test_short_pause_does_not_cut():
    assert len(run(Endpointer(silence=1.2), [1] * 20 + [0] * 20 + [1] * 20 + [0] * 60)) == 1


def test_click_is_ignored():
    assert run(Endpointer(), [0] * 10 + [1] * 2 + [0] * 100) == []


def test_junk_and_sentences():
    assert clean(["Субтитры сделал кто-то"]) == ""
    assert clean([" ... "]) == ""
    assert clean([" Клод, спасибо. На этом все.", " Продолжение следует..."]) == "Клод, спасибо. На этом все."
    assert clean(["Только entsprechendes алгор力夫烈林 новый новый"]) == ""
    assert clean(["Открой pull request в T3, café"]) == "Открой pull request в T3, café"
    assert sentences("Да. Давай так и сделаем. А потом?") == ["Да. Давай так и сделаем.", "А потом?"]


def test_speakable():
    assert speakable("**Готово**: в 2 тредах T3, смотри [сюда](https://a.b/c) `x`") == \
        "Готово: в два тредах тэ три, смотри сюда"
    assert speakable("```py\nprint(1)\n```") == "код пропускаю."
    assert "клод" in speakable("Claude ответил").lower()


def test_stressed(tmp_path, monkeypatch):
    import server
    f = tmp_path / "stress.txt"
    f.write_text("осм+елюсь\nз+амок\n")
    monkeypatch.setattr(server, "STRESS", f)
    assert server.stressed("Осмелюсь сказать: замок, замокли.") == "Осм+елюсь сказать: з+амок, замокли."


def test_attachments():
    from dialog import attachments
    assert attachments("Готово, график на экране.\n\n![погода](/tmp/a b.png)") == ("Готово, график на экране.", ["/tmp/a b.png"])
    assert attachments("Вот [отчёт](~/x.pdf), смотри.\n- [второй](</tmp/y.pdf>)") == ("Вот отчёт, смотри.", ["~/x.pdf", "/tmp/y.pdf"])
    assert attachments("![a](/tmp/a.png)") == ("", ["/tmp/a.png"])
    assert attachments("Смотри [сайт](https://a.b/c).") == ("Смотри [сайт](https://a.b/c).", [])


def test_publish_only_attached(tmp_path, monkeypatch):
    import server
    monkeypatch.setattr(server, "TOKEN", tmp_path / "t")
    f = tmp_path / "отчёт.pdf"
    f.write_bytes(b"x")
    d = server.publish(str(f))
    assert d["type"] == "file" and d["size"] == 1 and server.files[d["id"]] == f
    assert server.publish(str(f))["id"] == d["id"]
    assert server.publish(str(tmp_path / "нет.pdf"))["type"] == "error"


def test_farewell():
    from dialog import farewell
    assert farewell("Хорошей прогулки!\n\n[[конец разговора]]") == ("Хорошей прогулки!", True)
    assert farewell("[[Конец]]") == ("", True)
    assert farewell("Разговор ещё не конец.") == ("Разговор ещё не конец.", False)
