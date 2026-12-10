/* Theme: follows the system setting until the user picks one with the toggle.
 * Loaded in <head> so the right palette is set before first paint. */
(function () {
  'use strict';
  var KEY = 'edl.theme';
  var system = window.matchMedia('(prefers-color-scheme: light)');
  var choice = null;
  try {
    var saved = localStorage.getItem(KEY);
    if (saved === 'light' || saved === 'dark') choice = saved;
  } catch (e) { /* storage blocked: the choice lasts for this visit */ }

  var SUN = 'M12 7a5 5 0 1 0 0 10 5 5 0 0 0 0-10ZM2 13h2a1 1 0 1 0 0-2H2a1 1 0 1 0 0 2Zm18 0h2a1 1 0 1 0 0-2h-2a1 1 0 1 0 0 2ZM11 2v2a1 1 0 1 0 2 0V2a1 1 0 1 0-2 0Zm0 18v2a1 1 0 1 0 2 0v-2a1 1 0 1 0-2 0ZM5.99 4.58a1 1 0 0 0-1.41 1.41l1.06 1.06a1 1 0 0 0 1.41-1.41L5.99 4.58Zm12.37 12.37a1 1 0 0 0-1.41 1.41l1.06 1.06a1 1 0 0 0 1.41-1.41l-1.06-1.06Zm1.06-10.96a1 1 0 0 0-1.41-1.41l-1.06 1.06a1 1 0 0 0 1.41 1.41l1.06-1.06ZM7.05 18.36a1 1 0 0 0-1.41-1.41l-1.06 1.06a1 1 0 0 0 1.41 1.41l1.06-1.06Z';
  var MOON = 'M12 3a9 9 0 1 0 9 9c0-.46-.04-.92-.1-1.36a5.39 5.39 0 0 1-4.4 2.26 5.4 5.4 0 0 1-3.14-9.8c-.44-.06-.9-.1-1.36-.1Z';

  function systemTheme() { return system.matches ? 'light' : 'dark'; }

  function apply() {
    var theme = choice || systemTheme();
    document.documentElement.setAttribute('data-theme', theme);
    var btn = document.getElementById('themeBtn');
    if (btn) {
      var next = theme === 'light' ? 'dark' : 'light';
      document.getElementById('themeIcon').setAttribute('d', next === 'light' ? SUN : MOON);
      btn.setAttribute('aria-label', 'Switch to ' + next + ' theme');
      btn.title = 'Switch to ' + next + ' theme' + (choice ? '' : ' (currently following the system setting)');
    }
    return theme;
  }

  // Switch palettes in one step rather than letting every element fade separately.
  function switchTo(fn) {
    var root = document.documentElement;
    root.classList.add('theme-switching');
    fn();
    void root.offsetWidth;
    setTimeout(function () { root.classList.remove('theme-switching'); }, 60);
  }

  function toggle() {
    var next = apply() === 'light' ? 'dark' : 'light';
    // Choosing what the system already uses means "follow the system" again.
    choice = next === systemTheme() ? null : next;
    try {
      if (choice) localStorage.setItem(KEY, choice); else localStorage.removeItem(KEY);
    } catch (e) { /* not persisted */ }
    switchTo(apply);
  }

  apply();
  system.addEventListener('change', function () { switchTo(apply); });
  document.addEventListener('DOMContentLoaded', function () {
    apply();
    document.getElementById('themeBtn').addEventListener('click', toggle);
  });
})();
