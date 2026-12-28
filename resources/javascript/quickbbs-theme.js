/*
 * Theme modes: auto, light and dark.
 *
 * Loaded in <head> without defer, so that the theme is on <html> before the
 * page is drawn. Auto, the default, follows the operating system and changes
 * with it. The mode is kept in localStorage. <html> carries two attributes:
 *   data-theme       light or dark, read by Bulma and the QuickBBS stylesheets
 *   data-theme-mode  auto, light or dark, read by the navbar button's icons
 */
(function () {
    'use strict';

    const STORAGE_KEY = 'quickbbs-theme-mode';
    const systemDark = window.matchMedia('(prefers-color-scheme: dark)');

    const MODES = ['auto', 'light', 'dark'];

    function storedMode() {
        // localStorage throws when the browser blocks site data.
        try {
            const mode = localStorage.getItem(STORAGE_KEY);
            return MODES.includes(mode) ? mode : 'auto';
        } catch (e) {
            return 'auto';
        }
    }

    function applyMode(mode) {
        const root = document.documentElement;
        root.dataset.themeMode = mode;
        root.dataset.theme = mode === 'auto' ? (systemDark.matches ? 'dark' : 'light') : mode;
    }

    applyMode(storedMode());
    systemDark.addEventListener('change', () => applyMode(document.documentElement.dataset.themeMode));
    // Fired when another tab changes the mode.
    window.addEventListener('storage', () => applyMode(storedMode()));

    // Delegated on document because HTMX swaps replace the navbar.
    document.addEventListener('click', (evt) => {
        if (!evt.target.closest('[data-theme-toggle]')) {
            return;
        }
        const current = MODES.indexOf(document.documentElement.dataset.themeMode);
        const mode = MODES[(current + 1) % MODES.length];
        try {
            localStorage.setItem(STORAGE_KEY, mode);
        } catch (e) {
            // The mode then lasts until the next page load.
        }
        applyMode(mode);
    });
})();
