// Читаем только меню расширения. У вариантов есть обработчики автозаполнения.
function readMenus(passive = false) {
    const roots = [...document.querySelectorAll(
        "body, #syncshare-root, .que :is(div,span,label,p,li,td):not([data-syncshare-widget])"
    )].map(e => e.openOrClosedShadowRoot).filter(Boolean);
    const verdicts = {
        "rgb(249, 58, 91)": "incorrect",
        "rgb(250, 154, 15)": "partially_correct",
        "rgb(39, 153, 58)": "correct",
    };
    const labelOf = item => item.querySelector(":scope > .item-label")?.textContent.trim();
    function parse(menu) {
        const statistics = [], suggestions = [];
        for (const section of menu.querySelectorAll(":scope > .menu-item")) {
            const name = labelOf(section);
            const counts = ["Статистика", "Statistics", "Submissions"].includes(name);
            if (!counts && !["Рекомендации", "Suggestions", "Recommendations"].includes(name)) continue;
            for (const row of section.querySelectorAll(":scope > .sub-menu > .menu-item")) {
                const label = labelOf(row);
                const badge = row.querySelector(":scope > .postfix > .content");
                if (!label || !badge) continue;
                const metric = badge.textContent.trim();
                const verdict = verdicts[badge.style.color] || "unknown";
                if (counts && /^\d+$/.test(metric)) {
                    statistics.push({label, count: Number(metric), verdict});
                } else if (!counts && /^\d+(\.\d+)?%$/.test(metric)) {
                    const value = Number(metric.slice(0, -1));
                    if (value <= 100) suggestions.push({label, confidence_percent: value, verdict});
                }
            }
        }
        return {statistics, suggestions};
    }

    const result = {};
    const container = roots.find(r => r.host === document.body || r.host.id === "syncshare-root") || document.getElementById("syncshare-root");
    if (!container) return {};
    const showing = () => [...container.querySelectorAll("ul.syncshare-cm:not([hidden])")];
    if (passive) {
        const widgets = roots.filter(root => root.host.closest(".que") && root.querySelector("span.icon svg")).length;
        return {widgets, visible: showing().map(parse)};
    }
    if (showing().length) return {}; // Уже открытое пользователем меню не трогаем.
    for (const root of roots) {
        const host = root.host;
        const q = host.closest(".que");
        const button = root.querySelector("span.icon");
        if (!q || !root.querySelector("slot") || !button?.querySelector("svg") || button.style.cursor !== "pointer") continue;
        if (!button.getClientRects().length || getComputedStyle(button).visibility !== "visible") continue;
        button.click();
        const menus = showing();
        if (menus.length === 1) {
            const group = parse(menus[0]);
            const tr = host.closest("tr");
            if (tr) group.row = [...q.querySelectorAll(".answer tr")].indexOf(tr) + 1;
            const checkbox = host.querySelector("input[type=checkbox]");
            if (checkbox) group.option = [...q.querySelectorAll(".answer input[type=checkbox]")].indexOf(checkbox) + 1;
            if (group.statistics.length || group.suggestions.length) (result[q.id] ??= []).push(group);
        }
        window.dispatchEvent(new Event("scroll"));
    }
    return result;
}

document.addEventListener("mirea-sdo-read-hints", () => {
    if (location.pathname !== "/mod/quiz/attempt.php") return;
    document.dispatchEvent(new CustomEvent("mirea-sdo-hints", {detail: JSON.stringify(readMenus())}));
});

document.addEventListener("mirea-sdo-observe", () => {
    if (location.pathname !== "/mod/quiz/attempt.php") return;
    document.dispatchEvent(new CustomEvent("mirea-sdo-visible", {detail: JSON.stringify(readMenus(true))}));
});
