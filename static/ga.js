/*
 * Google Analytics start-up (public pages only). Kept out of the HTML so the
 * site's Content-Security-Policy can forbid inline scripts entirely. The
 * measurement id comes from this tag's data-ga-id attribute.
 */
window.dataLayer = window.dataLayer || [];
function gtag() { window.dataLayer.push(arguments); }
gtag("js", new Date());
gtag("config", document.currentScript.getAttribute("data-ga-id"));
