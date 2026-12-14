/* Shared browser behaviour for the local household budget app. */
(() => {
    "use strict";

    let monthNavigationInProgress = false;

    /* Attach a Flask-WTF CSRF token to every POST form in the hosted app. */
    document.addEventListener("submit", (event) => {
        const form = event.target;
        if (!(form instanceof HTMLFormElement) || form.method.toLowerCase() !== "post") return;
        const token = document.querySelector('meta[name="csrf-token"]')?.content;
        if (!token) return;
        let field = form.querySelector('input[name="csrf_token"]');
        if (!field) {
            field = document.createElement("input");
            field.type = "hidden";
            field.name = "csrf_token";
            form.appendChild(field);
        }
        field.value = token;
    }, true);

    /* The amount field uses a numeric keypad without number-input wheel steppers. */
    document.addEventListener("input", (event) => {
        const field = event.target.closest("#entry-amount");
        if (!field) return;

        const oldValue = field.value;
        const oldCursor = field.selectionStart;
        const cleanValue = oldValue.replace(/[^0-9]/g, "").slice(0, 12);
        if (oldValue !== cleanValue) {
            field.value = cleanValue;
            if (typeof oldCursor === "number" && field.setSelectionRange) {
                const nextCursor = Math.min(oldCursor, cleanValue.length);
                field.setSelectionRange(nextCursor, nextCursor);
            }
        }
    });

    /* Home dashboard visibility preferences are saved locally in this browser. */
    const HOME_LAYOUT_KEY = "kakeibo.homeLayout.v1";
    const HOME_LAYOUT_MEMORY = new Map();
    const HOME_WIDGET_DEFAULTS = Object.freeze({
        summary: true,
        calendar: true,
        category: true,
        budget: true,
        quick: true,
        upcoming: true,
        recent: true,
        comparison: true
    });

    function readHomeLayout() {
        try {
            let raw = null;
            try {
                raw = window.localStorage.getItem(HOME_LAYOUT_KEY);
            } catch (_storageError) {
                raw = HOME_LAYOUT_MEMORY.get(HOME_LAYOUT_KEY) || null;
            }
            const stored = JSON.parse(raw || "{}");
            return Object.fromEntries(
                Object.entries(HOME_WIDGET_DEFAULTS).map(([key, defaultValue]) => [
                    key,
                    typeof stored[key] === "boolean" ? stored[key] : defaultValue
                ])
            );
        } catch (_error) {
            return { ...HOME_WIDGET_DEFAULTS };
        }
    }

    function saveHomeLayout(layout) {
        const serialized = JSON.stringify(layout);
        try {
            window.localStorage.setItem(HOME_LAYOUT_KEY, serialized);
            HOME_LAYOUT_MEMORY.set(HOME_LAYOUT_KEY, serialized);
            return true;
        } catch (_error) {
            // Keep the current session usable in restricted/private browser contexts.
            HOME_LAYOUT_MEMORY.set(HOME_LAYOUT_KEY, serialized);
            return false;
        }
    }

    function applyHomeLayout() {
        const layout = readHomeLayout();

        document.querySelectorAll("[data-home-widget]").forEach((widget) => {
            const key = widget.dataset.homeWidget;
            widget.hidden = layout[key] === false;
        });

        document.querySelectorAll("[data-widget-toggle]").forEach((toggle) => {
            const key = toggle.dataset.widgetToggle;
            toggle.checked = layout[key] !== false;
        });

        document.querySelectorAll(".dashboard-grid, .overview-tools-grid, .secondary-grid").forEach((grid) => {
            const visibleWidgets = Array.from(grid.children).filter((child) =>
                child.matches("[data-home-widget]") && !child.hidden
            );
            grid.hidden = visibleWidgets.length === 0;
            grid.classList.toggle("has-one-widget", visibleWidgets.length === 1);
        });
    }

    function setHomeCustomizerOpen(open) {
        const panel = document.getElementById("home-customizer");
        const trigger = document.getElementById("toggle-home-customizer");
        if (!panel || !trigger) return;
        panel.hidden = !open;
        trigger.setAttribute("aria-expanded", String(open));
        if (open) {
            panel.querySelector("input[data-widget-toggle]")?.focus();
        }
    }

    applyHomeLayout();

    document.addEventListener("change", (event) => {
        const toggle = event.target.closest("[data-widget-toggle]");
        if (!toggle) return;

        const key = toggle.dataset.widgetToggle;
        if (!(key in HOME_WIDGET_DEFAULTS)) return;

        const layout = readHomeLayout();
        layout[key] = toggle.checked;
        const saved = saveHomeLayout(layout);
        applyHomeLayout();

        const status = document.getElementById("home-customizer-status");
        if (status) {
            status.textContent = saved
                ? "表示設定を保存しました。"
                : "このブラウザーでは設定を保存できませんでした。";
        }
    });

    /* Sidebar and home customizer controls use delegation, including after month updates. */
    function closeSidebar() {
        document.body.classList.remove("sidebar-open");
        const toggle = document.getElementById("sidebar-toggle");
        if (toggle) {
            toggle.setAttribute("aria-expanded", "false");
            toggle.setAttribute("aria-label", "メニューを開く");
        }
    }

    document.addEventListener("click", (event) => {
        if (event.target.closest("#toggle-home-customizer")) {
            const panel = document.getElementById("home-customizer");
            setHomeCustomizerOpen(Boolean(panel?.hidden));
            return;
        }

        if (event.target.closest("#close-home-customizer")) {
            setHomeCustomizerOpen(false);
            return;
        }

        if (event.target.closest("#reset-home-layout")) {
            const saved = saveHomeLayout({ ...HOME_WIDGET_DEFAULTS });
            applyHomeLayout();
            const status = document.getElementById("home-customizer-status");
            if (status) {
                status.textContent = saved
                    ? "すべての項目を表示する初期設定に戻しました。"
                    : "このブラウザーでは設定を保存できませんでした。";
            }
            return;
        }

        const toggle = event.target.closest("#sidebar-toggle");
        if (toggle) {
            const isOpen = document.body.classList.toggle("sidebar-open");
            toggle.setAttribute("aria-expanded", String(isOpen));
            toggle.setAttribute("aria-label", isOpen ? "メニューを閉じる" : "メニューを開く");
            return;
        }

        if (event.target.closest("#sidebar-backdrop") || event.target.closest("#app-sidebar a")) {
            closeSidebar();
        }
    });

    document.addEventListener("keydown", (event) => {
        if (event.key === "Escape") closeSidebar();
    });

    /*
     * Month arrows load the next server-rendered month without a full page reload.
     * This avoids the visible page flash and jump caused by normal link navigation.
     */
    async function loadMonth(url, options = {}) {
        const shouldPushHistory = options.push !== false;
        if (monthNavigationInProgress) return;
        monthNavigationInProgress = true;

        const previousScrollY = window.scrollY;
        const requestedUrl = new URL(url, window.location.href);

        try {
            const response = await fetch(requestedUrl.href, {
                method: "GET",
                cache: "no-store",
                headers: {
                    "Accept": "text/html",
                    "X-Requested-With": "KakeiboMonthNavigation"
                }
            });

            if (!response.ok) throw new Error("月の読み込みに失敗しました。");

            const html = await response.text();
            const nextDocument = new DOMParser().parseFromString(html, "text/html");
            const pageInitializer = nextDocument.querySelector('script[data-page-init="index"]');

            // If the server returned an unexpected page, use ordinary navigation as a safe fallback.
            if (!nextDocument.querySelector(".calendar-grid") || !pageInitializer) {
                window.location.assign(requestedUrl.href);
                return;
            }

            const initializerCode = pageInitializer.textContent;
            document.body.innerHTML = nextDocument.body.innerHTML;
            document.title = nextDocument.title || "家計簿 | ホーム";

            if (shouldPushHistory) {
                window.history.pushState({ kakeiboMonth: true }, "", requestedUrl.href);
            }

            closeSidebar();

            // Scripts inserted through innerHTML are inert, so execute only the page initializer explicitly.
            const inertInitializer = document.querySelector('script[data-page-init="index"]');
            if (inertInitializer) inertInitializer.remove();

            const runner = document.createElement("script");
            runner.textContent = initializerCode;
            document.body.appendChild(runner);
            applyHomeLayout();

            window.scrollTo(0, previousScrollY);
            document.dispatchEvent(new CustomEvent("kakeibo:month-updated", {
                detail: { url: requestedUrl.href }
            }));
        } catch (_error) {
            // Preserve navigation reliability if fetch is unavailable or interrupted.
            window.location.assign(requestedUrl.href);
        } finally {
            monthNavigationInProgress = false;
        }
    }

    document.addEventListener("click", (event) => {
        const link = event.target.closest("a[data-smooth-month]");
        if (!link || event.defaultPrevented) return;
        if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        if (link.target && link.target !== "_self") return;

        const targetUrl = new URL(link.href, window.location.href);
        if (targetUrl.origin !== window.location.origin) return;

        event.preventDefault();
        loadMonth(targetUrl.href, { push: true });
    });

    window.addEventListener("popstate", () => {
        if (document.querySelector(".calendar-grid")) {
            loadMonth(window.location.href, { push: false });
        }
    });
})();
