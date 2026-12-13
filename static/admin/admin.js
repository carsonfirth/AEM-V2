/*
 * admin.js: the editor that runs on the hidden admin copy of the site.
 *
 * The admin pages are the public pages plus this script. It adds:
 *
 *   - Sign-in with Cognito's hosted login page (OAuth code flow + PKCE).
 *     The ID token is kept in sessionStorage and sent to /api as a Bearer
 *     token; API Gateway rejects any request without a valid one.
 *   - A toolbar (bottom of the screen) with site-wide actions.
 *   - An Edit toggle. In edit mode, hovering a wrestler picture, a video, a
 *     category heading or a team heading shows a small menu of actions.
 *   - One modal dialog per action. Every failure is shown in full: what
 *     failed, the server's explanation, the error code and any details.
 *
 * Two admins can edit at the same time: the server applies each change to
 * the latest data and re-checks it there, so nobody's change is overwritten.
 * The page reloads after each change to show the result.
 *
 * Settings come from <script id="aem-admin-settings">: apiBase, root (this
 * admin copy's URL prefix), cognitoDomain and clientId. With no
 * cognitoDomain (local dev server) sign-in is skipped.
 *
 * Names and other data are only ever inserted with textContent (see h()),
 * never as HTML.
 */
(function () {
	"use strict";

	var settings = JSON.parse(document.getElementById("aem-admin-settings").textContent);
	var API = settings.apiBase || "/api";
	var ROOT = settings.root || "/";
	var LOCAL = !settings.cognitoDomain; // local dev server: no login
	var body = document.body;
	var WRESTLER_ID = body.getAttribute("data-wrestler-id"); // set on wrestler pages

	var state = null; // last GET /api/state: version, categories, teams, wrestlers
	var me = null; // {email, superuser}

	// =====================================================================
	// Small DOM helpers
	// =====================================================================

	/** h("div", {class: "x", onclick: fn}, "text", childNode, [more]) */
	function h(tag, attrs) {
		var el = document.createElement(tag);
		Object.keys(attrs || {}).forEach(function (k) {
			var v = attrs[k];
			if (v === null || v === undefined || v === false) return;
			if (k.slice(0, 2) === "on") el.addEventListener(k.slice(2), v);
			else if (k === "class") el.className = v;
			else if (k === "value") el.value = v;
			else if (k === "checked" || k === "disabled" || k === "selected") el[k] = !!v;
			else el.setAttribute(k, v === true ? "" : v);
		});
		for (var i = 2; i < arguments.length; i++) append(el, arguments[i]);
		return el;
	}

	function append(el, child) {
		if (child === null || child === undefined || child === false) return;
		if (Array.isArray(child)) child.forEach(function (c) { append(el, c); });
		else el.appendChild(child instanceof Node ? child : document.createTextNode(String(child)));
	}

	function clear(el) {
		while (el.firstChild) el.removeChild(el.firstChild);
		return el;
	}

	function mediaUrl(key) {
		return key ? "/" + key.split("/").map(encodeURIComponent).join("/") : "/placeholder.jpg";
	}

	function pageUrl(path) {
		return ROOT + path.split("/").map(encodeURIComponent).join("/") + "/";
	}

	function byName(a, b) {
		return a.name.localeCompare(b.name, undefined, { sensitivity: "base" });
	}

	/** Same rule as names.move_name_from_filename: text after the first "- ". */
	function moveNameFromFile(filename) {
		var stem = filename.replace(/\.[^.]+$/, "");
		var i = stem.indexOf("- ");
		return (i >= 0 ? stem.slice(i + 2) : stem).trim();
	}

	// =====================================================================
	// Sign-in (Cognito hosted UI, authorization code + PKCE)
	// =====================================================================

	var TOKEN_KEY = "aem.idToken";
	var EXPIRY_KEY = "aem.idTokenExpiry";
	var VERIFIER_KEY = "aem.pkceVerifier";
	var RETURN_KEY = "aem.returnTo";

	function redirectUri() {
		return location.origin + ROOT;
	}

	function token() {
		if (LOCAL) return "local";
		var t = sessionStorage.getItem(TOKEN_KEY);
		var exp = Number(sessionStorage.getItem(EXPIRY_KEY) || 0);
		return t && Date.now() < exp - 60000 ? t : null;
	}

	function base64url(bytes) {
		var s = "";
		bytes.forEach(function (b) { s += String.fromCharCode(b); });
		return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
	}

	async function signIn() {
		var verifier = base64url(crypto.getRandomValues(new Uint8Array(32)));
		var digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier));
		sessionStorage.setItem(VERIFIER_KEY, verifier);
		sessionStorage.setItem(RETURN_KEY, location.pathname + location.hash);
		var q = new URLSearchParams({
			response_type: "code",
			client_id: settings.clientId,
			redirect_uri: redirectUri(),
			scope: "openid email",
			code_challenge_method: "S256",
			code_challenge: base64url(new Uint8Array(digest)),
		});
		location.assign("https://" + settings.cognitoDomain + "/oauth2/authorize?" + q);
	}

	function signOut() {
		sessionStorage.removeItem(TOKEN_KEY);
		sessionStorage.removeItem(EXPIRY_KEY);
		if (LOCAL) return location.reload();
		var q = new URLSearchParams({ client_id: settings.clientId, logout_uri: redirectUri() });
		location.assign("https://" + settings.cognitoDomain + "/logout?" + q);
	}

	/** Back from the login page with ?code=...: swap it for tokens. */
	async function finishSignIn() {
		var params = new URLSearchParams(location.search);
		if (params.get("error")) {
			throw new Error("Sign-in failed: " + params.get("error") + " " +
				(params.get("error_description") || ""));
		}
		var code = params.get("code");
		if (!code) return false;
		var verifier = sessionStorage.getItem(VERIFIER_KEY);
		history.replaceState(null, "", location.pathname); // drop ?code from the address
		if (!verifier) throw new Error("Sign-in failed: the login was started in another tab. Sign in again.");
		var resp = await fetch("https://" + settings.cognitoDomain + "/oauth2/token", {
			method: "POST",
			headers: { "Content-Type": "application/x-www-form-urlencoded" },
			body: new URLSearchParams({
				grant_type: "authorization_code",
				client_id: settings.clientId,
				code: code,
				redirect_uri: redirectUri(),
				code_verifier: verifier,
			}),
		});
		var data = await resp.json().catch(function () { return {}; });
		if (!resp.ok || !data.id_token) {
			throw new Error("Sign-in failed: " + (data.error || resp.status) + ". Sign in again.");
		}
		sessionStorage.removeItem(VERIFIER_KEY);
		sessionStorage.setItem(TOKEN_KEY, data.id_token);
		sessionStorage.setItem(EXPIRY_KEY, String(Date.now() + (data.expires_in || 3600) * 1000));
		var back = sessionStorage.getItem(RETURN_KEY);
		sessionStorage.removeItem(RETURN_KEY);
		if (back && back !== location.pathname) location.replace(back);
		return true;
	}

	// =====================================================================
	// API calls
	// =====================================================================

	/** A failed API call, carrying the server's explanation. */
	function ApiError(status, code, message, details) {
		this.status = status;
		this.code = code;
		this.message = message;
		this.details = details;
	}

	/** Call the API; resolves to the JSON answer or throws an ApiError. */
	async function api(method, path, data) {
		var t = token();
		if (!t) {
			throw new ApiError(401, "signed_out", "You're not signed in (or your sign-in expired). " +
				"Use 'Sign in' in the toolbar, then try again.");
		}
		var opts = { method: method, headers: { Authorization: "Bearer " + t } };
		if (method !== "GET") {
			data = Object.assign({}, data || {});
			opts.headers["Content-Type"] = "application/json";
			opts.body = JSON.stringify(data);
		}
		var resp;
		try {
			resp = await fetch(API + path, opts);
		} catch (e) {
			throw new ApiError(0, "network_error", "Couldn't reach the server (" + e.message +
				"). Check your connection and try again. Nothing was changed.");
		}
		var text = await resp.text();
		var json = null;
		try { json = text ? JSON.parse(text) : {}; } catch (e) { /* handled below */ }
		if (!resp.ok) {
			if (json && json.error) {
				throw new ApiError(resp.status, json.error.code, json.error.message, json.error.details);
			}
			if (resp.status === 401) {
				throw new ApiError(401, "unauthorized", "The server didn't accept your sign-in " +
					"(it may have expired). Sign in again, then retry.");
			}
			if (resp.status === 403) {
				throw new ApiError(403, "forbidden", "The server refused this request (HTTP 403).");
			}
			if (resp.status === 429) {
				throw new ApiError(429, "too_many_requests", "Too many requests at once. Wait a few " +
					"seconds and try again.");
			}
			throw new ApiError(resp.status, "http_" + resp.status, "The server answered HTTP " +
				resp.status + ": " + text.slice(0, 300));
		}
		if (json === null) {
			throw new ApiError(resp.status, "bad_response", "The server's answer wasn't readable: " +
				text.slice(0, 300));
		}
		return json;
	}

	async function loadState() {
		state = await api("GET", "/state");
		return state;
	}

	function wrestlerById(id) {
		return state.wrestlers.filter(function (w) { return w.id === id; })[0];
	}

	function teamById(id) {
		return state.teams.filter(function (t) { return t.id === id; })[0];
	}

	function categoryById(id) {
		return state.categories.filter(function (c) { return c.id === id; })[0];
	}

	function teamsOf(wid) {
		return state.teams.filter(function (t) { return t.memberIds.indexOf(wid) >= 0; }).sort(byName);
	}

	// =====================================================================
	// Uploads: ask the API for a one-time upload form, send the file to S3
	// =====================================================================

	var LIMITS = { video: 2 * 1024 * 1024, image: 5 * 1024 * 1024 };

	function sizeText(n) {
		return n >= 1048576 ? (n / 1048576).toFixed(2) + " MB" : Math.round(n / 1024) + " KB";
	}

	/** Upload a File; resolves to the staging key the API action needs. */
	async function upload(file, kind, progress) {
		if (!file) throw new ApiError(400, "no_file", "Choose a file to upload first.");
		if (file.size > LIMITS[kind]) {
			throw new ApiError(400, "file_too_large", "'" + file.name + "' is " + sizeText(file.size) +
				"; the limit is " + sizeText(LIMITS[kind]) + ". Nothing was uploaded.");
		}
		progress("Preparing upload…");
		var ticket = await api("POST", "/uploads", { kind: kind, filename: file.name, size: file.size });
		progress("Uploading " + file.name + " (" + sizeText(file.size) + ")…");
		var resp;
		try {
			if (ticket.form.url.indexOf("/local-upload/") === 0) {
				resp = await fetch(ticket.form.url, { method: "PUT", body: file });
			} else {
				var form = new FormData();
				Object.keys(ticket.form.fields).forEach(function (k) { form.append(k, ticket.form.fields[k]); });
				form.append("file", file); // S3 requires the file to be the last field
				resp = await fetch(ticket.form.url, { method: "POST", body: form });
			}
		} catch (e) {
			throw new ApiError(0, "upload_failed", "The upload of '" + file.name + "' failed (" +
				e.message + "). Check your connection and try again. Nothing was changed.");
		}
		if (!resp.ok) {
			// S3 explains itself in XML: <Error><Code>EntityTooLarge</Code><Message>…
			var xml = await resp.text();
			var code = (xml.match(/<Code>([^<]*)<\/Code>/) || [])[1] || "http_" + resp.status;
			var msg = (xml.match(/<Message>([^<]*)<\/Message>/) || [])[1] || xml.slice(0, 200);
			if (code === "EntityTooLarge") msg = "The file is over the " + sizeText(LIMITS[kind]) + " limit.";
			if (code === "AccessDenied" && /expired/i.test(msg)) msg = "The upload form expired; try again.";
			throw new ApiError(resp.status, "upload_rejected", "Storage refused the upload of '" +
				file.name + "': " + msg, { storageCode: code });
		}
		return ticket.uploadKey;
	}

	// =====================================================================
	// Dialogs
	// =====================================================================

	/**
	 * Open a modal. build(dialog) fills dialog.content and returns nothing.
	 * dialog.run(label, fn) runs an action with the buttons disabled and
	 * shows any error in full inside the dialog.
	 */
	function openDialog(title, build) {
		var overlay = h("div", { class: "aem-overlay", role: "presentation" });
		var content = h("div", { class: "aem-dialog-body" });
		var errorBox = h("div", { class: "aem-error", role: "alert", hidden: true });
		var statusBox = h("div", { class: "aem-status", "aria-live": "polite" });
		var buttons = h("div", { class: "aem-buttons" });
		var box = h("div", { class: "aem-dialog", role: "dialog", "aria-modal": "true", "aria-label": title },
			h("div", { class: "aem-dialog-title" }, title,
				h("button", { class: "aem-x", type: "button", "aria-label": "Close", onclick: close }, "×")),
			content, statusBox, errorBox, buttons);
		overlay.appendChild(box);
		overlay.addEventListener("mousedown", function (e) { if (e.target === overlay && !dialog.busy) close(); });
		document.addEventListener("keydown", onKey);
		var opener = document.activeElement; // focus goes back here on close

		function onKey(e) {
			if (e.key === "Escape" && !dialog.busy) close();
			if (e.key === "Tab") {
				// Keep keyboard focus inside the dialog while it's open.
				var items = Array.prototype.filter.call(box.querySelectorAll(
					"button, input, select, textarea, a[href], [tabindex]"), function (el) {
					return !el.disabled && el.offsetParent !== null;
				});
				if (!items.length) return;
				var first = items[0], last = items[items.length - 1];
				if (e.shiftKey && (document.activeElement === first || !box.contains(document.activeElement))) {
					e.preventDefault();
					last.focus();
				} else if (!e.shiftKey && (document.activeElement === last || !box.contains(document.activeElement))) {
					e.preventDefault();
					first.focus();
				}
			}
		}

		function close() {
			document.removeEventListener("keydown", onKey);
			overlay.remove();
			if (opener && document.contains(opener)) opener.focus();
			if (dialog.onClose) dialog.onClose();
		}

		var dialog = {
			content: content,
			buttons: buttons,
			busy: false,
			close: close,
			onClose: null, // called after the dialog closes (any way)
			status: function (text) { statusBox.textContent = text || ""; },
			showError: function (err) { showError(errorBox, err); },
			clearError: function () { errorBox.hidden = true; clear(errorBox); },
			/** Add a button; primary buttons run their action through run(). */
			button: function (label, fn, opts) {
				opts = opts || {};
				var b = h("button", { type: "button", class: opts.danger ? "aem-danger" : opts.primary ? "aem-primary" : "",
					onclick: function () { opts.plain ? fn() : dialog.run(fn); } }, label);
				buttons.appendChild(b);
				return b;
			},
			run: async function (fn) {
				if (dialog.busy) return;
				dialog.busy = true;
				dialog.clearError();
				box.classList.add("aem-busy");
				Array.prototype.forEach.call(box.querySelectorAll("button, input, select, textarea"), function (el) {
					el.dataset.wasDisabled = el.disabled ? "1" : "";
					el.disabled = true;
				});
				try {
					await fn();
				} catch (err) {
					dialog.status("");
					dialog.showError(err);
				} finally {
					dialog.busy = false;
					box.classList.remove("aem-busy");
					Array.prototype.forEach.call(box.querySelectorAll("button, input, select, textarea"), function (el) {
						el.disabled = el.dataset.wasDisabled === "1";
					});
				}
			},
		};
		build(dialog);
		if (!buttons.querySelector(".aem-cancel")) {
			// "Close" when the dialog has no action of its own (it only shows things).
			buttons.insertBefore(h("button", { type: "button", class: "aem-cancel",
				onclick: function () { if (!dialog.busy) close(); } }, buttons.children.length ? "Cancel" : "Close"), buttons.firstChild);
		}
		document.body.appendChild(overlay);
		var first = content.querySelector("input:not([type=radio]):not([type=checkbox]), select, textarea");
		if (first) first.focus();
		return dialog;
	}

	/** Render an error: what failed, why, and the code/details for reference. */
	function showError(box, err) {
		clear(box);
		box.hidden = false;
		var e = err instanceof ApiError ? err
			: new ApiError(0, "browser_error", "Something went wrong in the page: " + (err && err.message || err));
		append(box, h("div", { class: "aem-error-msg" }, e.message));
		var meta = "Error code: " + e.code + (e.status ? " (HTTP " + e.status + ")" : "");
		append(box, h("div", { class: "aem-error-meta" }, meta));
		if (e.details && Object.keys(e.details).length) {
			var list = h("ul", { class: "aem-error-details" });
			Object.keys(e.details).forEach(function (k) {
				var v = e.details[k];
				list.appendChild(h("li", null, k + ": " + (Array.isArray(v) ? v.join(", ")
					: typeof v === "object" ? JSON.stringify(v) : v)));
			});
			box.appendChild(list);
		}
		if (e.status === 404 || e.status === 409) {
			// Usually: someone else changed or removed this item since the page loaded.
			box.appendChild(h("button", { type: "button", onclick: function () { location.reload(); } }, "Reload page"));
		}
		if (e.status === 401) {
			box.appendChild(h("button", { type: "button", onclick: signIn }, "Sign in again"));
		}
	}

	/** A labelled form row. */
	var fieldCount = 0;

	function field(label, control, hint) {
		// <label for> (not wrapping) so the field's name is just the label: a
		// wrapped <select> would add its current value to the name. Groups of
		// radios/checkboxes get a plain caption instead.
		var single = /^(INPUT|SELECT|TEXTAREA)$/.test(control.tagName);
		if (single && !control.id) control.id = "aem-f" + (++fieldCount);
		var caption = single ? h("label", { class: "aem-label", for: control.id }, label)
			: h("div", { class: "aem-label" }, label);
		return h("div", { class: "aem-field" }, caption, control,
			hint ? h("span", { class: "aem-hint" }, hint) : null);
	}

	// A V2 move name: Enter starts a new line, which is where the name breaks
	// over the video (the site checks every line fits). Without breaks the
	// name wraps by itself as usual.
	var LINE_BREAK_HINT = "Press Enter to choose where the name starts a new line over the video (V2). " +
		"Without that, long names break onto two lines by themselves.";
	function moveNameBox(value) {
		return h("textarea", { rows: 2, class: "aem-move-name", spellcheck: "false", value: value || "" });
	}
	function oneLine(text) {
		return text.trim().replace(/\s*\n\s*/g, " ");
	}

	function select(options, value) {
		return h("select", null, options.map(function (o) {
			return h("option", { value: o.value, selected: o.value === value }, o.label);
		}));
	}

	function radios(name, options, value) {
		return h("div", { class: "aem-radios" }, options.map(function (o) {
			return h("label", null, h("input", { type: "radio", name: name, value: o.value,
				checked: o.value === value, disabled: o.disabled }), " " + o.label);
		}));
	}

	function radioValue(container) {
		var r = container.querySelector("input[type=radio]:checked");
		return r ? r.value : null;
	}

	function fileInput(kind) {
		return h("input", { type: "file", accept: kind === "video" ? ".mp4,video/mp4" : ".jpg,.jpeg,.png,.webp,image/*" });
	}

	/** Searchable checkbox list of wrestlers (team members). */
	/** Searchable tick list of wrestlers. `onChange(ids)` runs after each tick/untick;
	 *  ids keep the order they were ticked in (the preselected ones first). */
	function wrestlerPicker(selected, onChange) {
		var chosen = new Set(selected || []);
		var search = h("input", { type: "search", placeholder: "Filter wrestlers…" });
		var list = h("div", { class: "aem-picker" });
		function draw() {
			clear(list);
			var term = search.value.toLowerCase();
			state.wrestlers.slice().sort(byName).forEach(function (w) {
				if (term && w.name.toLowerCase().indexOf(term) < 0 && !chosen.has(w.id)) return;
				list.appendChild(h("label", null, h("input", { type: "checkbox", checked: chosen.has(w.id),
					onchange: function (e) {
					e.target.checked ? chosen.add(w.id) : chosen.delete(w.id);
					if (onChange) onChange(Array.from(chosen));
				} }),
				" " + w.name + (w.status === "alumni" ? " (alumni)" : "")));
			});
		}
		search.addEventListener("input", draw);
		draw();
		return { el: h("div", null, search, list), value: function () { return Array.from(chosen); } };
	}

	/** After a change: tell the admin what happened, then show the new page. */
	function done(dialog, resp, goTo) {
		dialog.close();
		toast(resp.summary || "Done." , resp.note);
		var target = goTo === undefined ? location.pathname + location.hash : goTo;
		if (resp.note) return; // background rebuild: the admin reloads when it's done
		setTimeout(function () {
			if (target === location.pathname + location.hash) location.reload();
			else location.assign(target);
		}, 700);
	}

	function toast(text, note) {
		var t = h("div", { class: "aem-toast", role: "status" }, text, note ? h("div", { class: "aem-hint" }, note) : null);
		document.body.appendChild(t);
		setTimeout(function () { t.remove(); }, note ? 12000 : 4000);
	}

	// =====================================================================
	// Wrestler actions
	// =====================================================================

	function dialogAddWrestler() {
		openDialog("Add wrestler", function (d) {
			var name = h("input", { type: "text", autocomplete: "off" });
			var help = h("div", { class: "aem-suggest" });
			var gender = radios("gender", [{ value: "men", label: "Men" }, { value: "women", label: "Women" }], "men");
			var status = radios("status", [{ value: "active", label: "Active" }, { value: "alumni", label: "Alumni" }], "active");
			var pictureChoice = h("div");
			var file = fileInput("image");
			var rosterPick = null; // roster entry chosen for the picture
			var timer = null;
			var checkSeq = 0; // ignore answers to older keystrokes that arrive late

			function drawPictureChoice() {
				clear(pictureChoice);
				var opts = [
					{ value: "roster", label: rosterPick ? "AEW roster photo of " + rosterPick.name
						: "AEW roster photo (none found for this name)", disabled: !rosterPick },
					{ value: "upload", label: "Upload a picture" },
					{ value: "none", label: "Placeholder for now" },
				];
				pictureChoice.appendChild(radios("picture", opts, rosterPick ? "roster" : "upload"));
				if (rosterPick) pictureChoice.appendChild(h("img", { class: "aem-thumb", src: mediaUrl(rosterPick.image), alt: "" }));
				pictureChoice.appendChild(field("Picture file", file, "JPEG, PNG or WebP, up to 5 MB. It will be cropped square."));
			}

			async function check() {
				var seq = ++checkSeq;
				clear(help);
				rosterPick = null;
				if (!name.value.trim()) return drawPictureChoice();
				try {
					var r = await api("GET", "/roster/match?name=" + encodeURIComponent(name.value.trim()));
					if (seq !== checkSeq) return; // the name changed meanwhile
					rosterPick = r.exact;
					if (r.exact) help.appendChild(h("div", { class: "aem-ok" }, "✔ On the AEW roster as " + r.exact.name));
					var typed = name.value.trim();
					if (typed.length > 4 && typed === typed.toUpperCase() && /[A-Z].*\s/.test(typed)) {
						// All capitals with a space, e.g. "KYLE O'REILLY": probably not intended.
						help.appendChild(h("div", { class: "aem-hint" }, "The name is all capitals. It's shown on the " +
							"site exactly as typed, so check it (e.g. 'Kyle O'Reilly', but 'MJF')."));
					}
					if (r.suggestions.length) {
						help.appendChild(h("div", null, "Did you mean: ", r.suggestions.map(function (s) {
							return h("button", { type: "button", class: "aem-chip", onclick: function () {
								// Exactly as the roster writes it: capitals are never changed
								// (MJF stays MJF). The admin can still edit the name.
								name.value = s.name;
								check();
							} }, s.name);
						})));
					}
					if (!r.exact && !r.suggestions.length) {
						help.appendChild(h("div", { class: "aem-hint" }, r.rosterScrapedAt
							? "Not found on the AEW roster (downloaded " + r.rosterScrapedAt.slice(0, 10) + "). Check the spelling."
							: "The AEW roster hasn't been downloaded yet, so the spelling can't be checked."));
					}
					r.existing.forEach(function (w) {
						help.appendChild(h("div", { class: "aem-warn" }, "⚠ Already " +
							(w.removed ? "removed (see Restore wrestler): " : "on the site: ") + w.name));
					});
				} catch (err) {
					if (seq !== checkSeq) return;
					help.appendChild(h("div", { class: "aem-warn" }, "Couldn't check the name: " + err.message));
				}
				drawPictureChoice();
			}

			name.addEventListener("input", function () {
				clearTimeout(timer);
				timer = setTimeout(check, 400);
			});
			drawPictureChoice();
			append(d.content, [field("Name", name, "Spelled exactly as it should appear on the site."), help,
				field("Division", gender), field("Status", status), h("div", { class: "aem-label" }, "Picture"), pictureChoice]);

			d.button("Add wrestler", async function () {
				var source = radioValue(pictureChoice);
				var picture = { source: source };
				if (source === "roster") picture.rosterName = rosterPick.name;
				if (source === "upload") {
					if (!file.files[0]) throw new ApiError(400, "no_file", "Choose a picture file, or pick 'Placeholder for now'.");
					picture.uploadKey = await upload(file.files[0], "image", d.status);
				}
				d.status("Saving…");
				var resp = await api("POST", "/wrestlers", { name: name.value.trim(), gender: radioValue(gender),
					status: radioValue(status), picture: picture });
				done(d, resp, pageUrl(resp.result.path));
			}, { primary: true });
		});
	}

	function dialogRenameWrestler(w) {
		openDialog("Rename " + w.name, function (d) {
			var name = h("input", { type: "text", value: w.name });
			append(d.content, field("New name", name, "The page moves to a new address; the old address redirects to it."));
			d.button("Rename", async function () {
				var resp = await api("PATCH", "/wrestlers/" + w.id, { name: name.value.trim() });
				done(d, resp, WRESTLER_ID ? pageUrl(resp.result.path) : undefined);
			}, { primary: true });
		});
	}

	function dialogAliases(w) {
		openDialog("Aliases for " + w.name, function (d) {
			var input = h("textarea", { rows: 3 });
			input.value = (w.aliases || []).join("\n");
			append(d.content, field("One per line", input, "Used by search and to match the AEW roster (e.g. a former ring name)."));
			d.button("Save", async function () {
				var aliases = input.value.split("\n").map(function (s) { return s.trim(); }).filter(Boolean);
				done(d, await api("PATCH", "/wrestlers/" + w.id, { aliases: aliases }));
			}, { primary: true });
		});
	}

	function quickEdit(w, fieldName, value) {
		openDialog("Confirm", function (d) {
			var text = fieldName === "gender"
				? "Move " + w.name + " to " + (value === "men" ? "Men" : "Women") + "? Their page moves to a new address (the old one redirects)."
				: "Move " + w.name + " to " + (value === "alumni" ? "Alumni" : "Active") + "?";
			append(d.content, h("p", null, text));
			d.button("Yes", async function () {
				var data = {};
				data[fieldName] = value;
				var resp = await api("PATCH", "/wrestlers/" + w.id, data);
				done(d, resp, WRESTLER_ID ? pageUrl(resp.result.path) : undefined);
			}, { primary: true });
		});
	}

	function dialogRemoveWrestler(w) {
		openDialog("Remove " + w.name, function (d) {
			var input = h("input", { type: "text", autocomplete: "off" });
			append(d.content, [
				h("p", null, "This removes " + w.name + "'s page and all their solo moves from the site. Team moves stay with " +
					"their teams. You can undo this with 'Restore wrestler' for 30 days."),
				field("Type the name to confirm: " + w.name, input),
			]);
			var go = d.button("Remove wrestler", async function () {
				var resp = await api("DELETE", "/wrestlers/" + w.id, { confirmName: input.value });
				done(d, resp, ROOT);
			}, { danger: true });
			go.disabled = true;
			input.addEventListener("input", function () { go.disabled = input.value.trim() !== w.name; });
		});
	}

	function dialogPicture(w) {
		openDialog("Profile picture: " + w.name, function (d) {
			var found = h("div", { class: "aem-compare" });
			var file = fileInput("image");
			append(d.content, [
				h("div", { class: "aem-compare" }, h("figure", null, h("img", { src: mediaUrl(w.picture), alt: "" }),
					h("figcaption", null, "Current"))),
				found,
				h("div", { class: "aem-row" },
					h("button", { type: "button", onclick: function () {
						d.run(async function () {
							clear(found);
							d.status("Checking the AEW roster…");
							var r = await api("GET", "/wrestlers/" + w.id + "/roster-picture");
							d.status(r.isNew ? "" : "This is the roster photo you already reviewed.");
							found.appendChild(h("figure", null, h("img", { src: mediaUrl(r.entry.image), alt: "" }),
								h("figcaption", null, "AEW roster: " + r.entry.name)));
							found.appendChild(h("button", { type: "button", class: "aem-primary", onclick: function () {
								d.run(async function () {
									d.status("Saving…");
									done(d, await api("POST", "/wrestlers/" + w.id + "/picture", { source: "roster" }));
								});
							} }, "Use this picture"));
						});
					} }, "Check AEW site for a new picture")),
				field("…or upload a picture", file, "JPEG, PNG or WebP, up to 5 MB. Cropped to a square."),
			]);
			d.button("Use placeholder", async function () {
				done(d, await api("POST", "/wrestlers/" + w.id + "/picture", { source: "placeholder" }));
			});
			d.button("Upload", async function () {
				var key = await upload(file.files[0], "image", d.status);
				d.status("Saving…");
				done(d, await api("POST", "/wrestlers/" + w.id + "/picture", { source: "upload", uploadKey: key }));
			}, { primary: true });
		});
	}

	/** The action list for one wrestler (tile menu and wrestler-page toolbar). */
	function wrestlerActions(w) {
		return [
			!WRESTLER_ID && ["Open page", function () { location.assign(pageUrl(w.path)); }],
			["Rename", function () { dialogRenameWrestler(w); }],
			["Change picture", function () { dialogPicture(w); }],
			["Aliases", function () { dialogAliases(w); }],
			w.gender === "men" ? ["Move to Women", function () { quickEdit(w, "gender", "women"); }]
				: ["Move to Men", function () { quickEdit(w, "gender", "men"); }],
			w.status === "active" ? ["Move to Alumni", function () { quickEdit(w, "status", "alumni"); }]
				: ["Move to Active", function () { quickEdit(w, "status", "active"); }],
			["Remove…", function () { dialogRemoveWrestler(w); }, true],
		].filter(Boolean);
	}

	// =====================================================================
	// Move actions
	// =====================================================================

	function ownerPath(kind, id) {
		return (kind === "team" ? "/teams/" : "/wrestlers/") + id;
	}

	function moveInfo(el) {
		return {
			id: el.dataset.moveId,
			ownerKind: el.dataset.ownerKind,
			ownerId: el.dataset.ownerId,
			version: Number(el.dataset.version),
			categoryId: el.dataset.categoryId,
			name: el.dataset.moveName,
			text: el.dataset.moveText || el.dataset.moveName, // with line breaks, for editing
			sharedWith: el.dataset.sharedWith,
		};
	}

	function sharedNote(m) {
		return m.ownerKind === "team" && m.sharedWith
			? h("p", { class: "aem-note" }, "This move appears on " + m.sharedWith + "'s pages. Changes apply to all of them.")
			: null;
	}

	function categoryOptions() {
		return state.categories.map(function (c) {
			return { value: c.id, label: c.name + (c.kind === "team" ? " (tag team)" : "") };
		});
	}

	/**
	 * For a new team's name box: until the person types in (or clears) it, it
	 * follows the ticked members, e.g. "Aaron Solo & Ace Austin" (2+ members).
	 * Once they've touched it, it's theirs and is never overwritten.
	 * Returns the picker's onChange.
	 */
	function autoTeamName(input) {
		var auto = !input.value;
		input.addEventListener("input", function () { auto = false; });
		return function (ids) {
			if (!auto) return;
			input.value = ids.length >= 2 ? ids.map(function (id) {
				var m = wrestlerById(id);
				return m ? m.name : id;
			}).join(" & ") : "";
		};
	}

	/** Team chooser for team categories: this wrestler's teams + "New team…". */
	function teamChooser(wid) {
		var teams = teamsOf(wid);
		var sel = select(teams.map(function (t) { return { value: t.id, label: t.name }; })
			.concat([{ value: "__new", label: "New team…" }]), teams.length ? teams[0].id : "__new");
		var newName = h("input", { type: "text", placeholder: "e.g. Private Party" });
		var picker = wrestlerPicker([wid], autoTeamName(newName));
		var newBox = h("div", { class: "aem-subform" }, field("Team name", newName), field("Members", picker.el));
		// Who does the move: every member by default; untick anyone who doesn't.
		var whoList = h("div", { class: "aem-checks aem-performers" });
		var whoBox = h("div", null, field("Who does this move?", whoList,
			"The move only shows on the pages of the members ticked here."));
		function sync() {
			newBox.hidden = sel.value !== "__new";
			clear(whoList);
			var t = sel.value === "__new" ? null : teamById(sel.value);
			whoBox.hidden = !t || t.memberIds.length < 2;
			if (!t) return;
			t.memberIds.forEach(function (id) {
				var m = wrestlerById(id);
				whoList.appendChild(h("label", null, h("input", { type: "checkbox", checked: true, value: id }),
					" " + (m ? m.name : id)));
			});
		}
		sel.addEventListener("change", sync);
		sync();
		return {
			el: h("div", null, field("Team", sel, "The move is shown on the page of every member who does it."), whoBox, newBox),
			/** The members ticked as doing the move, or null for everyone (incl. a new team). */
			performers: function () {
				if (sel.value === "__new" || whoBox.hidden) return null;
				var boxes = whoList.querySelectorAll("input[type=checkbox]");
				var ids = [];
				boxes.forEach(function (b) { if (b.checked) ids.push(b.value); });
				if (!ids.length) throw new ApiError(400, "no_performers", "Tick at least one member who does this move.");
				return ids.length === boxes.length ? null : ids;
			},
			/** Re-select a team (after its list changed) and refresh the checkboxes. */
			choose: function (teamId) { sel.value = teamId; sync(); },
			/** The team id to use, creating the team first if needed. */
			resolve: async function (d) {
				if (sel.value !== "__new") return sel.value;
				d.status("Creating team…");
				var resp = await api("POST", "/teams", { name: newName.value.trim(), memberIds: picker.value() });
				state.teams.push({ id: resp.result.teamId, name: newName.value.trim(), memberIds: picker.value(), moves: 0 });
				sel.insertBefore(h("option", { value: resp.result.teamId }, newName.value.trim()), sel.firstChild);
				sel.value = resp.result.teamId; // a retry won't create it twice
				sync();
				return resp.result.teamId;
			},
		};
	}

	/**
	 * Add a move. People often add 10+ moves in a row, so after each save the
	 * window opens again instead of reloading the page, with the last move's
	 * Type, Category and Team already chosen (the next one is usually the same);
	 * the page reloads once, when the window is finally closed, to show them.
	 * `batch` carries those choices and the names added so far between windows.
	 */
	function dialogAddMove(wid, presetCategory, presetTeam, batch) {
		var w = wrestlerById(wid);
		batch = batch || { version: "2", added: [] };
		openDialog("Add move for " + w.name, function (d) {
			var reopening = false;
			d.onClose = function () {
				if (!reopening && batch.added.length) location.reload();
			};
			if (batch.added.length) {
				var last = batch.added[batch.added.length - 1];
				if (batch.categoryId && categoryById(batch.categoryId)) presetCategory = batch.categoryId;
				if (batch.teamId) presetTeam = batch.teamId;
				d.content.appendChild(h("p", { class: "aem-added", role: "status" },
					"✔ " + (last.replaced ? "Replaced" : "Added") + " '" + last.name + "'" + (batch.added.length > 1 ? " (" + batch.added.length + " moves so far)" : "") +
					". Add another, or close this window to see " + (batch.added.length > 1 ? "them" : "it") + " on the page."));
			}
			var version = radios("version", [
				{ value: "2", label: "V2: name shown as text over the video" },
				{ value: "1", label: "V1: name is already in the video" }], batch.version);
			var file = fileInput("video");
			var name = moveNameBox("");
			var cat = select(categoryOptions(), presetCategory || state.categories[0].id);
			var teamBox = h("div");
			var chooser = null;
			function syncCat() {
				clear(teamBox);
				chooser = null;
				if (categoryById(cat.value).kind === "team") {
					chooser = teamChooser(wid);
					teamBox.appendChild(chooser.el);
					var preset = presetTeam && teamById(presetTeam);
					if (preset && preset.memberIds.indexOf(wid) >= 0) chooser.choose(presetTeam);
				}
			}
			cat.addEventListener("change", syncCat);
			syncCat();
			// The upload is reused if the same file is sent again (e.g. after the
			// "already has a move called…" question), so it isn't uploaded twice.
			var uploaded = null; // { file, key }
			var duplicateBox = h("div");
			function resetQuestion() { clear(duplicateBox); }
			file.addEventListener("change", function () {
				if (file.files[0] && !name.value.trim()) name.value = moveNameFromFile(file.files[0].name);
				resetQuestion();
			});
			name.addEventListener("input", resetQuestion);
			append(d.content, [field("Type", version), field("Video", file, "MP4 only, up to 2 MB."),
				field("Move name", name, "Shown over the video (V2), and used by search and the text move list. " + LINE_BREAK_HINT),
				field("Category", cat), teamBox, duplicateBox]);

			async function save(ifDuplicate) {
				if (!file.files[0]) throw new ApiError(400, "no_file", "Choose the MP4 video to upload.");
				if (!name.value.trim()) throw new ApiError(400, "name_required", "Type the move's name.");
				var performers = chooser ? chooser.performers() : null;
				var owner = chooser ? "/teams/" + (await chooser.resolve(d)) : "/wrestlers/" + wid;
				if (!uploaded || uploaded.file !== file.files[0]) {
					uploaded = { file: file.files[0], key: await upload(file.files[0], "video", d.status) };
				}
				d.status("Saving…");
				var body = { version: Number(radioValue(version)), name: name.value.trim(),
					categoryId: cat.value, uploadKey: uploaded.key };
				if (ifDuplicate) body.ifDuplicate = ifDuplicate;
				if (performers) body.performerIds = performers;
				var resp;
				try {
					resp = await api("POST", owner + "/moves", body);
				} catch (err) {
					if (!(err instanceof ApiError) || err.code !== "duplicate_move") throw err;
					d.status("");
					askDuplicate(err);
					return;
				}
				finish(resp, owner);
			}

			// Same name already on this wrestler (or team): replace it, or keep both?
			function askDuplicate(err) {
				clear(duplicateBox);
				append(duplicateBox, h("div", { class: "aem-note aem-duplicate", role: "alert" },
					h("p", null, err.message),
					h("div", { class: "aem-row" },
						h("button", { type: "button", class: "aem-primary", onclick: function () { d.run(function () { return save("replace"); }); } },
							"Replace the existing move"),
						h("button", { type: "button", onclick: function () { d.run(function () { return save("add"); }); } },
							"Add as a duplicate"))));
				duplicateBox.querySelector("button").focus();
			}

			function finish(resp, owner) {
				toast(resp.summary || "Added.");
				batch.added.push({ name: oneLine(name.value), replaced: !!(resp.result && resp.result.replaced) });
				batch.version = radioValue(version);
				batch.categoryId = cat.value;
				batch.teamId = chooser ? owner.split("/").pop() : null;
				reopening = true;
				d.close();
				dialogAddMove(wid, presetCategory, presetTeam, batch);
			}

			d.button("Add move", function () { return save(null); }, { primary: true });
		});
	}

	function dialogRenameMove(m) {
		if (m.version !== 2) {
			return openDialog("Rename move", function (d) {
				append(d.content, h("p", null, "'" + m.name + "' is a V1 video: its name is part of the video itself, so " +
					"it can't be renamed here. Use 'Change to V2' to upload a version without the name burned in."));
			});
		}
		openDialog("Rename move", function (d) {
			var name = moveNameBox(m.text);
			append(d.content, [sharedNote(m), field("Name", name, LINE_BREAK_HINT)]);
			d.button("Rename", async function () {
				done(d, await api("PATCH", ownerPath(m.ownerKind, m.ownerId) + "/moves/" + m.id, { name: name.value.trim() }));
			}, { primary: true });
		});
	}

	function dialogMoveCategory(m) {
		openDialog("Change category: " + m.name, function (d) {
			var cat = select(categoryOptions(), m.categoryId);
			var extra = h("div");
			var fromKind = categoryById(m.categoryId).kind;
			var chooser = null;
			var memberSel = null;
			function sync() {
				clear(extra);
				chooser = memberSel = null;
				var toKind = categoryById(cat.value).kind;
				if (fromKind === "solo" && toKind === "team") {
					chooser = teamChooser(m.ownerId);
					extra.appendChild(chooser.el);
				} else if (fromKind === "team" && toKind === "solo") {
					var team = teamById(m.ownerId);
					memberSel = select(team.memberIds.map(function (id) {
						return { value: id, label: wrestlerById(id).name };
					}), WRESTLER_ID && team.memberIds.indexOf(WRESTLER_ID) >= 0 ? WRESTLER_ID : team.memberIds[0]);
					extra.appendChild(field("Which member keeps it?", memberSel,
						"It will only be on that wrestler's page."));
				}
			}
			cat.addEventListener("change", sync);
			append(d.content, [sharedNote(m), field("Category", cat), extra]);
			d.button("Save", async function () {
				var data = { categoryId: cat.value };
				if (chooser) data.newOwner = { kind: "team", id: await chooser.resolve(d) };
				if (memberSel) data.newOwner = { kind: "wrestler", id: memberSel.value };
				done(d, await api("PATCH", ownerPath(m.ownerKind, m.ownerId) + "/moves/" + m.id, data));
			}, { primary: true });
		});
	}

	function dialogUpgradeMove(m) {
		var label = m.version === 1 ? "Change to V2" : "Replace video";
		openDialog(label + ": " + m.name, function (d) {
			var file = fileInput("video");
			var name = moveNameBox(m.text);
			append(d.content, [sharedNote(m),
				h("p", null, m.version === 1
					? "Upload the new video (without the name in it). The name below is shown over it."
					: "Upload a new video for this move. Its category and team stay the same."),
				field("New video", file, "MP4 only, up to 2 MB, without the name in it."), field("Name", name, LINE_BREAK_HINT)]);
			d.button(label, async function () {
				if (!name.value.trim()) throw new ApiError(400, "name_required", "Type the move's name.");
				var key = await upload(file.files[0], "video", d.status);
				d.status("Saving…");
				done(d, await api("POST", ownerPath(m.ownerKind, m.ownerId) + "/moves/" + m.id + "/upgrade",
					{ uploadKey: key, name: name.value.trim() }));
			}, { primary: true });
		});
	}

	function dialogRemoveMove(m) {
		var here = document.body.dataset.wrestlerId;
		var hereName = document.body.dataset.wrestlerName;
		var url = ownerPath(m.ownerKind, m.ownerId) + "/moves/" + m.id;
		openDialog("Remove move", function (d) {
			if (m.ownerKind === "team" && m.sharedWith && here) {
				// A tag-team move: take this wrestler off it, or remove it from the team.
				append(d.content, [h("p", null, "'" + m.name + "' is a tag-team move, also on " + m.sharedWith + "'s pages."),
					h("p", { class: "aem-hint" }, "“Only " + hereName + "” keeps it on the others' pages. “All members” removes it from every page.")]);
				d.button("Remove for only " + hereName, async function () {
					done(d, await api("DELETE", url, { onlyWrestlerId: here }));
				}, { danger: true });
				d.button("Remove for all members of the tag team", async function () {
					done(d, await api("DELETE", url, {}));
				}, { danger: true });
				return;
			}
			append(d.content, [sharedNote(m), h("p", null, "Remove '" + m.name + "'?")]);
			d.button("Remove", async function () {
				done(d, await api("DELETE", url, {}));
			}, { danger: true });
		});
	}

	function moveActions(m) {
		return [
			["Rename", function () { dialogRenameMove(m); }],
			["Change category", function () { dialogMoveCategory(m); }],
			m.version === 1 ? ["Change to V2", function () { dialogUpgradeMove(m); }]
				: ["Replace video", function () { dialogUpgradeMove(m); }],
			["Remove…", function () { dialogRemoveMove(m); }, true],
		];
	}

	// =====================================================================
	// Categories
	// =====================================================================

	function dialogCategories() {
		openDialog("Manage categories", function (d) {
			var list = h("ol", { class: "aem-list" });
			var order = state.categories.map(function (c) { return c.id; });
			var saveOrder = null;
			function draw() {
				clear(list);
				order.forEach(function (id, i) {
					var c = categoryById(id);
					list.appendChild(h("li", null,
						h("span", { class: "aem-grow" }, c.name + (c.kind === "team" ? " (tag team)" : "")),
						h("button", { type: "button", title: "Move up", disabled: i === 0, onclick: function () { swap(i, i - 1); } }, "↑"),
						h("button", { type: "button", title: "Move down", disabled: i === order.length - 1,
							onclick: function () { swap(i, i + 1); } }, "↓"),
						h("button", { type: "button", onclick: function () { d.close(); dialogRenameCategory(c); } }, "Rename"),
						h("button", { type: "button", class: "aem-danger", onclick: function () {
							d.run(async function () {
								if (!confirm("Remove the category '" + c.name + "'?")) return;
								done(d, await api("DELETE", "/categories/" + c.id, {}));
							});
						} }, "Remove")));
				});
			}
			function swap(a, b) {
				var t = order[a];
				order[a] = order[b];
				order[b] = t;
				saveOrder.disabled = false;
				draw();
			}
			var newName = h("input", { type: "text", placeholder: "New category name" });
			var newKind = select([{ value: "solo", label: "Solo moves" }, { value: "team", label: "Tag team moves (split by team)" }], "solo");
			draw();
			append(d.content, [list, h("p", { class: "aem-hint" }, "Empty categories are hidden on the site. A category " +
				"can only be removed once no moves use it. Renaming or reordering rebuilds every page (about a minute)."),
			h("div", { class: "aem-row" }, newName, newKind, h("button", { type: "button", onclick: function () {
				d.run(async function () {
					done(d, await api("POST", "/categories", { name: newName.value.trim(), kind: newKind.value }));
				});
			} }, "Add category"))]);
			saveOrder = d.button("Save order", async function () {
				done(d, await api("POST", "/categories/reorder", { order: order }));
			}, { primary: true });
			saveOrder.disabled = true;
		});
	}

	/**
	 * The Moves page's suggested searches: clickable chips under its search
	 * box. Add, remove and reorder here; nothing is saved until "Save".
	 */
	function dialogMoveSuggestions() {
		openDialog("Move search suggestions", function (d) {
			var items = (state.moveSuggestions || []).slice();
			var list = h("ol", { class: "aem-list" });
			function draw() {
				clear(list);
				if (!items.length) list.appendChild(h("li", { class: "aem-hint" }, "No suggestions yet."));
				items.forEach(function (text, i) {
					list.appendChild(h("li", null,
						h("span", { class: "aem-grow" }, text),
						h("button", { type: "button", title: "Move up", disabled: i === 0, onclick: function () { swap(i, i - 1); } }, "↑"),
						h("button", { type: "button", title: "Move down", disabled: i === items.length - 1,
							onclick: function () { swap(i, i + 1); } }, "↓"),
						h("button", { type: "button", class: "aem-danger", onclick: function () {
							items.splice(i, 1);
							draw();
						} }, "Remove")));
				});
			}
			function swap(a, b) {
				var x = items[a];
				items[a] = items[b];
				items[b] = x;
				draw();
			}
			var newText = h("input", { type: "text", placeholder: "e.g. Brainbuster", "aria-label": "New suggestion" });
			function add() {
				var text = newText.value.trim().replace(/\s+/g, " ");
				if (!text) return;
				var taken = items.some(function (x) { return x.toLowerCase() === text.toLowerCase(); });
				if (!taken) items.push(text);
				newText.value = "";
				newText.focus();
				draw();
			}
			newText.addEventListener("keydown", function (e) {
				if (e.key === "Enter") {
					e.preventDefault();
					add();
				}
			});
			draw();
			append(d.content, [
				h("p", { class: "aem-hint" }, "These show as buttons under the search box on the Moves page. " +
					"Clicking one searches for it, so use words that match move names (e.g. \"Brainbuster\", \"German Suplex\")."),
				list,
				h("div", { class: "aem-row" }, newText, h("button", { type: "button", onclick: add }, "Add")),
			]);
			d.button("Save", async function () {
				add(); // a typed-but-not-added suggestion counts too
				done(d, await api("POST", "/move-suggestions", { suggestions: items }));
			}, { primary: true });
		});
	}

	function dialogRenameCategory(c) {
		openDialog("Rename category", function (d) {
			var name = h("input", { type: "text", value: c.name });
			var confirmBox = h("div");
			name.addEventListener("input", function () { clear(confirmBox); });
			append(d.content, [field("Name", name, "Every page is rebuilt in the background (about a minute)."), confirmBox]);
			async function rename() {
				done(d, await api("PATCH", "/categories/" + c.id, { name: name.value.trim() }));
			}
			// First click asks "are you sure"; the rename only happens from there.
			d.button("Rename", async function () {
				var to = name.value.trim();
				if (!to) throw new ApiError(400, "name_required", "Type the new name.");
				if (to === c.name) throw new ApiError(400, "unchanged", "That's already the category's name.");
				clear(confirmBox);
				append(confirmBox, h("div", { class: "aem-note aem-confirm", role: "alert" },
					h("p", null, "Are you sure? This renames '" + c.name + "' to '" + to + "' for ALL wrestlers, on every page of the site, not just this one."),
					h("div", { class: "aem-row" },
						h("button", { type: "button", class: "aem-danger", onclick: function () { d.run(rename); } },
							"Yes, rename for all wrestlers"),
						h("button", { type: "button", onclick: function () { clear(confirmBox); name.focus(); } }, "No, go back"))));
				confirmBox.querySelector("button").focus();
			}, { primary: true });
		});
	}

	// =====================================================================
	// Teams
	// =====================================================================

	function memberNames(t) {
		return t.memberIds.map(function (id) { var w = wrestlerById(id); return w ? w.name : id; }).join(", ");
	}

	function dialogTeams() {
		openDialog("Tag teams", function (d) {
			var search = h("input", { type: "search", placeholder: "Filter teams or members…" });
			var list = h("ul", { class: "aem-list aem-scroll" });
			function draw() {
				clear(list);
				var term = search.value.toLowerCase();
				state.teams.slice().sort(byName).forEach(function (t) {
					var text = t.name + " " + memberNames(t);
					if (term && text.toLowerCase().indexOf(term) < 0) return;
					list.appendChild(h("li", null,
						h("span", { class: "aem-grow" }, h("b", null, t.name), " — " + memberNames(t) + " (" + t.moves + " moves)"),
						h("button", { type: "button", onclick: function () { d.close(); dialogEditTeam(t); } }, "Edit")));
				});
			}
			search.addEventListener("input", draw);
			draw();
			append(d.content, [search, list]);
			d.button("New team", function () { d.close(); dialogEditTeam(null); }, { plain: true });
		});
	}

	function dialogEditTeam(t) {
		openDialog(t ? "Edit team: " + t.name : "New team", function (d) {
			var name = h("input", { type: "text", value: t ? t.name : "" });
			var picker = wrestlerPicker(t ? t.memberIds : WRESTLER_ID ? [WRESTLER_ID] : [],
				t ? null : autoTeamName(name));
			append(d.content, [field("Team name", name), field("Members", picker.el,
				"Team moves show on every member's page. Removing a member takes the team's moves off their page.")]);
			if (t) {
				d.button("Delete team", async function () {
					if (!confirm("Delete the team '" + t.name + "'?")) return;
					done(d, await api("DELETE", "/teams/" + t.id, {}));
				}, { danger: true });
			}
			d.button("Save", async function () {
				var data = { name: name.value.trim(), memberIds: picker.value() };
				done(d, t ? await api("PATCH", "/teams/" + t.id, data) : await api("POST", "/teams", data));
			}, { primary: true });
		});
	}

	// =====================================================================
	// Restore, picture review, access, rebuild
	// =====================================================================

	function dialogRestore() {
		openDialog("Restore wrestler", function (d) {
			var list = h("ul", { class: "aem-list" }, h("li", null, "Loading…"));
			append(d.content, [h("p", { class: "aem-hint" }, "Wrestlers removed in the last 30 days."), list]);
			d.run(async function () {
				var r = await api("GET", "/removed");
				clear(list);
				if (!r.removed.length) list.appendChild(h("li", null, "Nobody has been removed recently."));
				r.removed.forEach(function (x) {
					list.appendChild(h("li", null, h("span", { class: "aem-grow" }, h("b", null, x.name),
						" — removed " + x.removedAt.slice(0, 10) + " by " + x.removedBy + ", " + x.moves +
						" moves, " + x.daysLeft + " days left"),
					h("button", { type: "button", onclick: function () {
						d.run(async function () {
							var resp = await api("POST", "/removed/" + x.id + "/restore", {});
							done(d, resp, pageUrl(resp.result.path));
						});
					} }, "Restore")));
				});
			});
		});
	}

	function dialogPictureReview() {
		openDialog("Picture review", function (d) {
			var area = h("div", null, "Loading…");
			var info = h("p", { class: "aem-hint" });
			append(d.content, [info, area]);
			var queue = [];
			var i = 0;
			function draw() {
				clear(area);
				if (i >= queue.length) {
					area.appendChild(h("p", null, queue.length ? "All done. Reload the page to see the new pictures."
						: "No new roster pictures to review."));
					return;
				}
				var q = queue[i];
				area.appendChild(h("p", null, h("b", null, q.name), " (" + (i + 1) + " of " + queue.length + ")"));
				area.appendChild(h("div", { class: "aem-compare" },
					h("figure", null, h("img", { src: mediaUrl(q.currentPicture), alt: "" }), h("figcaption", null, "Current")),
					h("figure", null, h("img", { src: mediaUrl(q.rosterImage), alt: "" }), h("figcaption", null, "New on AEW roster"))));
				area.appendChild(h("div", { class: "aem-row" },
					h("button", { type: "button", onclick: function () { decide(q, "keep"); } }, "Keep current"),
					h("button", { type: "button", class: "aem-primary", onclick: function () { decide(q, "use"); } }, "Use new"),
					h("button", { type: "button", onclick: function () { i++; draw(); } }, "Skip for now")));
			}
			function decide(q, choice) {
				d.run(async function () {
					await api("POST", "/jobs/picture-review/" + q.wrestlerId, { choice: choice, rosterHash: q.rosterHash });
					i++;
					draw();
				});
			}
			function when(t) { return t ? t.replace("T", " ").slice(0, 16) + " UTC" : "?"; }
			// Loads the queue and the roster job's state. While a download is
			// running it checks again every 5 seconds, so the dialog updates by
			// itself when the download finishes (or fails).
			async function load() {
				var r = await api("GET", "/jobs/picture-review");
				queue = r.queue;
				i = 0;
				var job = r.rosterJob || {};
				var downloaded = r.rosterScrapedAt ? "AEW roster downloaded " + when(r.rosterScrapedAt) + "."
					: "The AEW roster hasn't been downloaded yet. Click 'Download roster again'.";
				if (job.state === "running") {
					info.textContent = "Downloading the AEW roster now (started " + when(job.startedAt) + ")… " + downloaded;
					setTimeout(function () { if (info.isConnected) d.run(load); }, 5000);
				} else if (job.state === "failed") {
					info.textContent = downloaded;
					d.showError(new ApiError(0, job.code || "roster_download_failed",
						"The last roster download (" + when(job.finishedAt) + ") failed: " + job.error));
				} else {
					info.textContent = downloaded;
				}
				draw();
			}
			d.run(load);
			d.button("Download roster again", async function () {
				var r = await api("POST", "/jobs/roster-refresh", {});
				d.status(r.note);
				setTimeout(function () { if (info.isConnected) d.run(load); }, 1500);
			});
		});
	}

	function dialogAccess() {
		openDialog("Admin access", function (d) {
			var list = h("ul", { class: "aem-list" }, h("li", null, "Loading…"));
			var email = h("input", { type: "email", placeholder: "name@example.com" });
			async function load() {
				var r = await api("GET", "/admins");
				clear(list);
				r.admins.forEach(function (a) {
					list.appendChild(h("li", null, h("span", { class: "aem-grow" }, a.email || a.username,
						a.superuser ? " (superuser)" : "", a.status === "FORCE_CHANGE_PASSWORD" ? " — invited, hasn't signed in yet" : ""),
					a.superuser ? null : h("button", { type: "button", class: "aem-danger", onclick: function () {
						d.run(async function () {
							if (!confirm("Revoke admin access for " + (a.email || a.username) + "?")) return;
							var resp = await api("DELETE", "/admins/" + encodeURIComponent(a.username), {});
							d.status(resp.summary);
							await load();
						});
					} }, "Revoke")));
				});
			}
			append(d.content, [list, field("Invite someone", email, "They get an e-mail with a temporary password.")]);
			d.button("Send invite", async function () {
				var resp = await api("POST", "/admins", { email: email.value.trim() });
				email.value = "";
				d.status(resp.summary);
				await load();
			}, { primary: true });
			d.run(load);
		});
	}

	/** The audit log, newest first (owner only): who changed what, and when. */
	function dialogRecentChanges() {
		openDialog("Recent changes", function (d) {
			var list = h("ul", { class: "aem-list aem-changes" });
			var count = h("p", { class: "aem-hint" }, "Loading…");
			var filter = h("input", { type: "search", placeholder: "e.g. a name, an email or 'Renamed'" });
			var older = h("button", { type: "button", hidden: true }, "Show older changes");
			var shown = 0, total = null, next = null;

			function when(at) {
				var t = new Date(at);
				return isNaN(t) ? String(at || "unknown time") : t.toLocaleString(undefined,
					{ year: "numeric", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
			}
			function row(e) {
				if (e.unreadable) {
					return h("li", { class: "aem-change" }, h("div", { class: "aem-warn" },
						"Couldn't read this entry (" + e.unreadable + "): " + e.key));
				}
				var details = [];
				if (e.action) details.push("Request: " + e.action);
				if (e.request && Object.keys(e.request).length) details.push(JSON.stringify(e.request, null, 2));
				if (e.result && Object.keys(e.result).length) details.push("Result: " + JSON.stringify(e.result, null, 2));
				if (e.purgedRemoved && e.purgedRemoved.length) details.push("Also purged (removed over 30 days ago): " + e.purgedRemoved.join(", "));
				return h("li", { class: "aem-change", "data-search": [e.by, e.summary, e.action].join(" ").toLowerCase() },
					h("div", { class: "aem-change-meta" }, when(e.at), " · ", e.by || "unknown"),
					h("div", { class: "aem-change-what" }, e.summary || e.action || "(no summary)"),
					details.length ? h("details", null, h("summary", null, "Details"),
						h("pre", { class: "aem-change-raw" }, details.join("\n"))) : null);
			}
			function applyFilter() {
				var q = filter.value.trim().toLowerCase(), visible = 0;
				list.querySelectorAll(".aem-change").forEach(function (li) {
					var hit = !q || (li.getAttribute("data-search") || "").indexOf(q) !== -1;
					li.hidden = !hit;
					if (hit) visible++;
				});
				count.textContent = (q ? visible + " of the " + shown + " loaded changes match. " : "") +
					"Showing the newest " + shown + (total !== null ? " of " + total : "") + " changes." +
					(next ? "" : " That's everything.");
			}
			async function load() {
				var r = await api("GET", "/audit" + (next ? "?before=" + encodeURIComponent(next) : ""));
				if (total === null) total = r.total;
				r.entries.forEach(function (e) { list.appendChild(row(e)); });
				shown += r.entries.length;
				next = r.nextBefore;
				older.hidden = !next;
				if (!shown) list.appendChild(h("li", null, "No changes recorded yet."));
				applyFilter();
			}
			filter.addEventListener("input", applyFilter);
			older.addEventListener("click", function () { d.run(load); });
			append(d.content, [field("Filter", filter, "Searches the changes loaded so far."), count,
				h("div", { class: "aem-scroll" }, list), older]);
			d.run(load);
		});
	}

	function dialogRebuild() {
		openDialog("Rebuild every page", function (d) {
			append(d.content, h("p", null, "Re-renders the whole site from the data (about a minute). Only needed after " +
				"a deploy changes the page design, or if a page looks out of date."));
			d.button("Rebuild", async function () {
				var resp = await api("POST", "/rebuild", {});
				d.close();
				toast("Rebuild started.", resp.note);
			}, { primary: true });
		});
	}

	// =====================================================================
	// Hover menus (edit mode) and toolbar
	// =====================================================================

	/** Open or close a menu holder, keeping aria-expanded in step. */
	function setOpen(holder, open) {
		holder.classList.toggle("aem-open", open);
		// Lift the whole tile/video/heading too: a tile that's focused (or
		// hovered) is its own layer, so its menu alone can't rise above the
		// next tile (on phones the next wrestler's picture covered the menu).
		if (holder.parentNode && holder.parentNode.classList) {
			holder.parentNode.classList.toggle("aem-has-open", open);
		}
		var btn = holder.querySelector("[aria-expanded]");
		if (btn) btn.setAttribute("aria-expanded", open ? "true" : "false");
	}

	function closeMenus(except) {
		document.querySelectorAll(".aem-open").forEach(function (o) { if (o !== except) setOpen(o, false); });
	}

	/** A small menu attached to an element, shown on hover in edit mode. */
	// Emoji shown before each admin button's text, so it's obvious at a glance
	// what a button does. They're aria-hidden: buttons keep plain-text names
	// for screen readers (and tests). Keyed by the button's text.
	var ICONS = {
		"Edit Mode": "✏️", "View Mode": "👁️", "Edit": "✏️", "More": "☰", "Sign out": "🚪", "Sign in": "🔑",
		"Add wrestler": "🤼", "Add move": "🎬", "Add move here": "🎬", "Add move for this team": "🎬",
		"Open page": "📄", "Rename": "🏷️", "Change picture": "🖼️", "Aliases": "🎭",
		"Move to Women": "♀️", "Move to Men": "♂️", "Move to Alumni": "🎓", "Move to Active": "✅",
		"Remove…": "🗑️", "Change category": "🗂️", "Change to V2": "⬆️", "Replace video": "🔄",
		"Rename category": "🏷️", "Manage categories": "🗂️", "Edit team": "👥", "Tag teams": "👥",
		"Restore wrestler": "♻️", "Move search suggestions": "💡", "Picture review": "🔍", "Recent changes": "🕘", "Admin access": "🔑", "Rebuild every page": "🛠️",
	};

	/** A button's content: its emoji (if it has one) and its text. */
	function labelled(text, iconKey) {
		var icon = ICONS[iconKey || text];
		return icon ? [h("span", { class: "aem-ico", "aria-hidden": "true" }, icon), text] : [text];
	}

	function attachMenu(el, label, getActions) {
		var menu = h("div", { class: "aem-menu" });
		var toggle = h("button", { type: "button", class: "aem-menu-btn", "aria-label": "Edit " + label,
			"aria-haspopup": "true", "aria-expanded": "false",
			onclick: function (e) {
				e.preventDefault();
				e.stopPropagation();
				clear(menu);
				getActions().forEach(function (a) {
					menu.appendChild(h("button", { type: "button", class: a[2] ? "aem-danger" : "", onclick: function (ev) {
						ev.preventDefault();
						ev.stopPropagation();
						setOpen(holder, false);
						a[1]();
					} }, labelled(a[0])));
				});
				closeMenus(holder);
				setOpen(holder, !holder.classList.contains("aem-open"));
			} }, labelled("Edit"));
		var holder = h("div", { class: "aem-hover" }, toggle, menu);
		el.classList.add("aem-editable");
		el.appendChild(holder);
	}

	function attachMenus() {
		// Moves page: an Edit button at the end of the suggested searches.
		var search = document.querySelector(".movesearch");
		if (search) {
			var chips = search.querySelector(".movesearch-suggestions");
			if (!chips) { // no suggestions yet: make room for the button
				chips = h("div", { class: "movesearch-suggestions" });
				var input = document.getElementById("moveSearch");
				input.parentNode.insertBefore(chips, input.nextSibling);
			}
			chips.appendChild(h("button", { type: "button", class: "aem-menu-btn aem-edit-suggestions",
				title: "Edit the suggested searches", onclick: dialogMoveSuggestions }, labelled("Edit suggestions", "Edit")));
		}

		document.querySelectorAll(".pfp[data-wrestler-id]").forEach(function (el) {
			var w = wrestlerById(el.dataset.wrestlerId);
			if (w) attachMenu(el, w.name, function () { return wrestlerActions(w); });
		});
		document.querySelectorAll(".video[data-move-id]").forEach(function (el) {
			var m = moveInfo(el);
			attachMenu(el, m.name, function () { return moveActions(m); });
		});
		document.querySelectorAll(".textheading[data-category-id]").forEach(function (el) {
			var c = categoryById(el.dataset.categoryId);
			if (!c) return;
			attachMenu(el, c.name, function () {
				return [
					WRESTLER_ID && ["Add move here", function () { dialogAddMove(WRESTLER_ID, c.id); }],
					["Rename category", function () { dialogRenameCategory(c); }],
					["Manage categories", dialogCategories],
				].filter(Boolean);
			});
		});
		document.querySelectorAll(".teamheading[data-team-id]").forEach(function (el) {
			var t = teamById(el.dataset.teamId);
			if (!t) return;
			attachMenu(el, t.name, function () {
				var teamCat = state.categories.filter(function (c) { return c.kind === "team"; })[0];
				return [
					WRESTLER_ID && teamCat && ["Add move for this team", function () { dialogAddMove(WRESTLER_ID, teamCat.id, t.id); }],
					["Edit team", function () { dialogEditTeam(t); }],
				].filter(Boolean);
			});
		});
		document.addEventListener("click", function () { closeMenus(null); });
		document.addEventListener("keydown", function (e) { if (e.key === "Escape") closeMenus(null); });
	}

	function setEditing(on) {
		body.classList.toggle("aem-editing", on);
		sessionStorage.setItem("aem.editing", on ? "1" : "");
		var btn = document.getElementById("aem-edit-toggle");
		if (btn) {
			// The button names the mode it switches to. Neither saves anything:
			// every change is saved when it's confirmed in its own window.
			var next = on ? "View Mode" : "Edit Mode";
			clear(btn);
			append(btn, labelled(next));
			btn.title = on ? "Hide the edit buttons (changes are already saved)" : "Show edit buttons on everything";
			btn.setAttribute("aria-pressed", on ? "true" : "false");
		}
	}

	function toolbar(signedIn, message) {
		var bar = h("div", { class: "aem-toolbar", role: "toolbar", "aria-label": "Admin" });
		bar.appendChild(h("span", { class: "aem-brand" }, "AEM admin"));
		if (message) bar.appendChild(h("span", { class: "aem-warn" }, message));
		if (!signedIn) {
			bar.appendChild(h("button", { type: "button", class: "aem-primary", onclick: signIn }, labelled("Sign in")));
			document.body.appendChild(bar);
			reserveToolbarSpace(bar);
			return;
		}
		var w = WRESTLER_ID && wrestlerById(WRESTLER_ID);
		var items = [
			h("button", { type: "button", id: "aem-edit-toggle", class: "aem-primary", "aria-pressed": "false",
				onclick: function () { setEditing(!body.classList.contains("aem-editing")); } }, labelled("Edit Mode")),
			w ? h("button", { type: "button", onclick: function () { dialogAddMove(w.id); } }, labelled("Add move")) : null,
			w ? menuButton(w.name, wrestlerActions(w), "Add wrestler") : null,
			// Adding wrestlers belongs on the Home and Alumni pages only.
			w ? null : h("button", { type: "button", onclick: dialogAddWrestler }, labelled("Add wrestler")),
			menuButton("More", [
				["Manage categories", dialogCategories],
				["Tag teams", dialogTeams],
				["Restore wrestler", dialogRestore],
				["Picture review", dialogPictureReview],
				me.superuser && ["Recent changes", dialogRecentChanges],
				me.superuser && ["Admin access", dialogAccess],
				me.superuser && ["Rebuild every page", dialogRebuild],
			].filter(Boolean)),
			h("span", { class: "aem-grow" }),
			h("span", { class: "aem-user" }, me.email || ""),
			h("button", { type: "button", onclick: signOut }, labelled("Sign out")),
		];
		append(bar, items);
		document.body.appendChild(bar);
		reserveToolbarSpace(bar);
	}

	/** Pad the page by the toolbar's real height so it never covers content. */
	function reserveToolbarSpace(bar) {
		var fit = function () { body.style.paddingBottom = bar.offsetHeight + 16 + "px"; };
		fit();
		window.addEventListener("resize", fit);
	}

	/** A toolbar button that opens a small upward menu. */
	function menuButton(label, actions, iconKey) {
		var menu = h("div", { class: "aem-menu aem-menu-up" });
		var holder = h("div", { class: "aem-hover aem-toolbar-menu" });
		var btn = h("button", { type: "button", "aria-haspopup": "true", "aria-expanded": "false", onclick: function (e) {
			e.stopPropagation();
			clear(menu);
			actions.forEach(function (a) {
				menu.appendChild(h("button", { type: "button", class: a[2] ? "aem-danger" : "", onclick: function (ev) {
					ev.stopPropagation();
					setOpen(holder, false);
					a[1]();
				} }, labelled(a[0])));
			});
			closeMenus(holder);
			setOpen(holder, !holder.classList.contains("aem-open"));
		} }, labelled(label + " ▾", iconKey || label));
		append(holder, [btn, menu]);
		return holder;
	}

	// =====================================================================
	// Start-up
	// =====================================================================

	async function start() {
		body.classList.add("aem-admin");
		try {
			await finishSignIn();
		} catch (err) {
			return toolbar(false, err.message);
		}
		if (!token()) return toolbar(false, "");
		try {
			me = await api("GET", "/me");
			await loadState();
		} catch (err) {
			if (err.status === 401) return toolbar(false, "Your sign-in expired.");
			toolbar(false, "");
			return openDialog("Couldn't load the admin tools", function (d) { d.showError(err); });
		}
		toolbar(true);
		attachMenus();
		setEditing(sessionStorage.getItem("aem.editing") === "1");
	}

	// Exposed for the end-to-end tests only.
	window.aemAdmin = { state: function () { return state; } };
	start();
})();
