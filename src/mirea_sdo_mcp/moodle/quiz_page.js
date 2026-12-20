// Один снимок отображаемой страницы. Не читаем скрытые поля, скрипты или cookie.
() => {
    const text = node => (node?.innerText ?? node?.textContent ?? "").trim();
    const visible = node => node.getClientRects().length > 0;
    const all = (root, selector) => Array.from(root.querySelectorAll(selector)).filter(visible);
    const main = document.querySelector('[role="main"], #region-main') || document.body;
    function moodle(q) {
        const verdict = q.classList.contains("correct") ? "correct"
            : q.classList.contains("partiallycorrect") ? "partially_correct"
            : q.classList.contains("incorrect") ? "incorrect" : "unknown";
        const mark = text(q.querySelector(".grade")).replaceAll(",", ".")
            .match(/(-?\d+(?:\.\d+)?)\s+(?:из|out of)\s+(\d+(?:\.\d+)?)/i);
        let credit = "unknown";
        if (mark && Number(mark[2]) > 0) {
            const score = Number(mark[1]), max = Number(mark[2]);
            if (score === max) credit = "full";
            else if (score === 0) credit = "zero";
            else if (score > 0 && score < max) credit = "partial";
        }
        const right = q.querySelector(".rightanswer");
        return {verdict, credit, right_answer: right && visible(right) ? text(right) : null};
    }
    const questions = all(main, ".que").map(q => {
        const result = {
            id: q.id, moodle: moodle(q), number: text(q.querySelector(".qno")),
            text: text(q.querySelector(".qtext") || q.querySelector(".formulation")),
            grade: text(q.querySelector(".grade")), feedback: text(q.querySelector(".outcome")),
        };
        const area = q.querySelector(".formulation") || q;
        const figures = all(area, "img, canvas, svg").filter(el =>
            !el.closest(".icon, .MathJax, mjx-container, .accesshide, button"));
        if (figures.length) result.illustrations = figures.map(el =>
            el.getAttribute("alt") || el.getAttribute("aria-label") || "");
        if (all(area, "math, .MathJax, mjx-container, .katex, .filter_mathjaxloader_equation").length)
            result.has_math = true;
        const items = all(q, ".sortablelist > li [data-itemcontent]");
        if (q.matches(".ddwtos")) {
            // Moodle moves each word next to its target after the animation.
            // A filled slot has a visible word in place of the empty drop.
            const drops = Array.from(area.querySelectorAll(".drop"));
            const drags = all(area, ".draghome:not(.dragplaceholder)");
            const num = (el, prefix) => Number([...el.classList].find(c =>
                c.startsWith(prefix) && /^\d+$/.test(c.slice(prefix.length)))?.slice(prefix.length));
            const group = el => num(el, "group");
            const choice = el => num(el, "choice");
            const ready = drags.every(d => d.matches(".unplaced, .placed") && !d.matches(".infinite"));
            if (drops.length && drags.length && ready && drops.every(group) && drags.every(group)
                && drags.every(choice) && drops.every((d,i) => num(d, "place") === i+1)) {
                drags.sort((a,b) => group(a) - group(b) || choice(a) - choice(b));
                const answer = drops.map((d, i) =>
                    drags.findIndex(w => w.classList.contains("inplace" + (i + 1))) + 1);
                if (drops.every((d,i) => visible(d) || answer[i])) {
                    return {...result, kind: "ddwtos", options: drags.map(text), answer,
                        groups: drags.map(group), choices: drags.map(choice), targets: drops.map(group)};
                }
            }
        }
        const gaps = q.matches(".gapselect");
        const selects = all(q, gaps ? ".formulation select" : ".answer select");
        if (q.matches(".multianswer")) {
            const controls = all(area, "input, select, textarea");
            if (controls.length && controls.every(c => c.matches('input[type="text"], input[type="number"], select'))) {
                const rows = controls.map((c, i) => ({
                    label: String(i + 1),
                    options: c.matches("select") ? Array.from(c.options).slice(1).map(o => o.text.trim()) : null,
                }));
                const answer = controls.map(c => c.matches("select") ? c.selectedIndex : c.value);
                return {...result, kind: "cloze", rows, answer};
            }
            return {...result, kind: "manual", content: text(area)};
        }
        const choices = all(q, '.answer input[type="radio"], .answer input[type="checkbox"]');
        const fields = all(q, '.answer input[type="text"], .answer input[type="number"], .answer textarea');
        if (q.matches(".ordering") && items.length) {
            return {...result, kind: "ordering", options: items.map(text)};
        }
        if ((gaps || q.matches(".match")) && selects.length) {
            const rows = selects.map((s, i) => ({
                label: gaps ? String(i + 1) : text(s.closest("tr")?.querySelector(".text")),
                options: Array.from(s.options).slice(1).map(o => o.text.trim()),
            }));
            return {...result, kind: gaps ? "gapselect" : "match", rows, answer: selects.map(s => s.selectedIndex)};
        }
        if (q.matches(".multichoice, .truefalse") && choices.length) {
            const options = choices.map(c => text(c.parentElement.querySelector('[data-region="answer-label"], label') || c.parentElement));
            const answer = choices.flatMap((c, i) => c.checked ? [i + 1] : []);
            return {...result, kind: choices[0].type === "radio" ? "single" : "multiple", options, answer};
        }
        if (q.matches(".shortanswer, .numerical") && fields.length === 1 && !selects.length) {
            return {...result, kind: "text", answer: fields[0].value};
        }
        return {...result, kind: "manual", content: text(q.querySelector(".formulation"))};
    });
    return {
        title: document.title,
        time_left: text(document.querySelector("#quiz-time-left, #quiz-timer")),
        summary: text(main.querySelector(".quizsummaryofattempt, .quizreviewsummary")),
        questions,
        navigation: all(main, "#mod_quiz-next-nav, #mod_quiz-prev-nav").map(b => b.value || text(b)),
        notices: all(main, ".alert, .error, .validationerror").map(text),
    };
}
