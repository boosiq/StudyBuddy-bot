"""Quick self-check for formula/markdown formatting: python test_format.py"""
from bot import grade_quiz, latex_to_text, parse_answers, prepare_html, split_quiz_key

assert latex_to_text(r"a_n = a_1 \cdot q^{(n-1)}") == "aₙ = a₁ · q⁽ⁿ⁻¹⁾"
assert latex_to_text(r"a_n = a_1 + (n-1) \cdot d") == "aₙ = a₁ + (n-1) · d"
assert latex_to_text(r"\frac{a+b}{2}") == "ᵃ⁺ᵇ⁄₂"
assert latex_to_text(r"\frac{1}{2}") == "½"
assert latex_to_text(r"S_n = \frac{n}{2} \cdot (a_1 + a_n)") == "Sₙ = ⁿ⁄₂ · (a₁ + aₙ)"
assert latex_to_text(r"\frac{15}{7}") == "¹⁵⁄₇"
assert latex_to_text(r"\sqrt{16} = 4") == "√16 = 4"
assert latex_to_text(r"x_{1,2} = \frac{-b \pm \sqrt{D}}{2a}") == "x₁,₂ = (-b ± √D)/(2a)"
assert latex_to_text(r"x^2 \leq 9") == "x² ≤ 9"
assert latex_to_text(r"S_{n} = \frac{b_1(q^n - 1)}{q - 1}") == "Sₙ = (b₁(qⁿ - 1))/(q - 1)"  # no small glyph for q

quiz2 = ("1. Что такое прогрессия?\nА) Первое\nБ) Второе\n\n"
         "2. Сумма?\nА) \\(S_n = \\frac{n}{2} \\cdot (a_1 + a_n)\\)\nБ) \\(S_n = n \\cdot d\\)\n")
out2 = prepare_html(quiz2)
assert out2.startswith("1. Что такое прогрессия?\nА) Первое\nБ) Второе\n\n2. Сумма?\nА) Sₙ = ⁿ⁄₂ · (a₁ + aₙ)"), out2
assert "•" not in out2, out2
assert prepare_html("Формула:\n\\[S = \\frac{a+b}{2}\\]") == "Формула:\n\nS = ᵃ⁺ᵇ⁄₂"
assert latex_to_text(r"\text{м}^{2}") == "м²"

quiz = (
    "**1. Какой член прогрессии можно получить из \\(a_1\\) и \\(q\\)?**\n\n"
    "- А) \\(a_n = a_1 \\cdot q^{n-1}\\)\n- Б) \\(a_n = a_1 + (n-1) \\cdot q\\)\n"
)
out = prepare_html(quiz)
assert "<strong>1. Какой член прогрессии можно получить из a₁ и q?</strong>" in out, out
assert "• А) aₙ = a₁ · qⁿ⁻¹\n• Б)" in out, out
assert "FORMULA" not in out and "\\" not in out and "<ul>" not in out, out

assert prepare_html("2 < 3 & 4 > 1") == "2 &lt; 3 &amp; 4 &gt; 1"

# Quiz: hidden key is cut out, grading is done by code (the case from the screenshot).
text, key = split_quiz_key("1. Вопрос\nА) x\n\nПришли ответы: 1А 2Б 3В 4А 5Б.\n**КЛЮЧ:** 1А 2Б 3А 4А 5А")
assert "КЛЮЧ" not in text and text.endswith("1А 2Б 3В 4А 5Б."), text
assert key == {1: "А", 2: "Б", 3: "А", 4: "А", 5: "А"}, key
assert split_quiz_key("Ключевой момент: без ключа") == ("Ключевой момент: без ключа", {})
assert parse_answers("1а, 2) б 3-В 4A 5B") == {1: "А", 2: "Б", 3: "В", 4: "А", 5: "В"}

verdict, wrong = grade_quiz(key, parse_answers("1А 2Б 3А 4А 5А"))
assert wrong == [] and verdict.endswith("Итог: 5 из 5 🎉"), verdict
verdict, wrong = grade_quiz(key, parse_answers("1А 2В 3А 5А"))
assert "2. В ❌ (верно: Б)" in verdict and "4. — ❌ (верно: А)" in verdict, verdict
assert verdict.endswith("Итог: 3 из 5") and len(wrong) == 2, verdict

# Memory: 'ЗАПОМНИ' lines are cut out of the answer and saved to users/<id>.md.
import bot, tempfile
from pathlib import Path
answer, facts = bot.split_memory("Привет, Аня!\n\n**ЗАПОМНИ:** зовут Аня, 8 класс\nЗАПОМНИ: путает знаки")
assert answer == "Привет, Аня!" and facts == ["зовут Аня, 8 класс", "путает знаки"], (answer, facts)
assert bot.split_memory("Запомни правило: a² − b²") == ("Запомни правило: a² − b²", [])
bot.USERS_DIR = Path(tempfile.mkdtemp()) / "users"
assert bot.load_memory(1) == ""
bot.save_memory(1, facts)
lines = bot.load_memory(1).splitlines()
assert len(lines) == 2 and lines[0].endswith(": зовут Аня, 8 класс") and lines[1].endswith(": путает знаки"), lines
assert bot.load_memory(2) == ""
bot.delete_memory(1)
assert bot.load_memory(1) == ""
bot.delete_memory(1)  # deleting twice must not crash
print("OK")
