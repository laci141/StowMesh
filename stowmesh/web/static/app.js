// Small behaviour of the office web without inline scripts (the web's Content-Security-Policy allows only this file).
document.addEventListener("click", (e) => {
    const nav = e.target.closest("[data-nav-toggle]");
    if (nav) {
        nav.setAttribute("aria-expanded", document.documentElement.classList.toggle("nav-open") ? "true" : "false");
    }
    const all = e.target.closest("[data-check-all]");
    if (all && all.form) {
        for (const b of all.form.querySelectorAll(`input[name="${all.dataset.checkAll}"]`)) b.checked = all.checked;
    }
});
document.addEventListener("submit", (e) => {
    const text = e.target.dataset && e.target.dataset.confirm;
    if (text && !window.confirm(text)) e.preventDefault();
});
