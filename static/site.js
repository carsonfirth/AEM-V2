/*
 * site.js: the only script on public pages. It replaces V1's inline scripts:
 *
 *   1. Sticky navigation bar once it scrolls out of view.
 *   2. Search box: on the home/alumni pages it filters wrestler tiles by
 *      name; on a wrestler page it filters videos by move name.
 *   3. Lazy video loading: each <video> starts with its URL in
 *      <source data-src>, and the real src is only set when the video is
 *      about to scroll into view. This keeps bandwidth (and cost) down.
 *   4. The Moves page's search over every wrestler's moves.
 *
 * No API is called. Everything is in the HTML, except the Moves page's move
 * index, a static file (/moves/index.json) rebuilt with the pages.
 */
(function () {
	"use strict";

	// ---- 1. Sticky navigation -------------------------------------------
	// Once the nav scrolls out of view it is fixed to the top. A spacer of the
	// same height takes its place so the page doesn't jump, and --nav-height
	// lets CSS keep headings clear of it when jumping to a category.
	var navbar = document.getElementById("navbar");
	if (navbar) {
		var spacer = document.createElement("div");
		spacer.setAttribute("aria-hidden", "true");
		navbar.parentNode.insertBefore(spacer, navbar);
		var stickyAt = 0;
		var measure = function () {
			var wasSticky = navbar.classList.contains("sticky");
			navbar.classList.remove("sticky");
			spacer.style.height = "";
			stickyAt = navbar.getBoundingClientRect().top + window.pageYOffset;
			document.documentElement.style.setProperty("--nav-height", navbar.offsetHeight + "px");
			if (wasSticky) update();
		};
		var update = function () {
			var stick = window.pageYOffset >= stickyAt;
			if (stick !== navbar.classList.contains("sticky")) {
				spacer.style.height = stick ? navbar.offsetHeight + "px" : "";
				navbar.classList.toggle("sticky", stick);
			}
		};
		measure();
		window.addEventListener("load", function () { measure(); update(); }); // logo loaded
		window.addEventListener("resize", function () { measure(); update(); });
		window.addEventListener("scroll", update, { passive: true });
	}

	// ---- 2. Search -------------------------------------------------------
	// Home / alumni: wrestler tiles, matched on the picture's alt text (name
	// plus aliases) or a tag team they're in (data-teams). Wrestler page:
	// videos, matched on the move name or, for team moves, the team (data-team).
	// Sections left with nothing to show are hidden, and a message appears
	// when nothing matches at all.
	function anyVisible(container, selector) {
		var items = container.querySelectorAll(selector);
		for (var i = 0; i < items.length; i++) {
			if (items[i].style.display !== "none") return true;
		}
		return false;
	}

	// A wrestler's page (moves, no roster tiles). Only here does the search go
	// into the address (to share a link to one move) and do quotes match a
	// whole move name: "Canadian Destroyer" shows that move but not
	// "Rolling Canadian Destroyer". Home and Alumni search as before.
	var wrestlerPage = !document.querySelector(".pfp") && !!document.querySelector(".video");

	function exactTerm(term) {
		var m = wrestlerPage && /^["\u201c\u201d](.+)["\u201c\u201d]$/.exec(term);
		return m ? m[1].trim() : null;
	}

	function filter(term) {
		var shown = 0;
		var exact = exactTerm(term);
		var tiles = document.getElementsByClassName("pfp");
		for (var i = 0; i < tiles.length; i++) {
			var hit = tileText(tiles[i]).indexOf(term) !== -1;
			tiles[i].style.display = hit ? "" : "none";
			if (hit) shown++;
		}
		var videos = document.getElementsByClassName("video");
		for (var j = 0; j < videos.length; j++) {
			var video = videos[j].querySelector("video");
			var name = (video ? (video.getAttribute("aria-label") || "") : "").toLowerCase();
			var label = name + " | " + (videos[j].getAttribute("data-team") || "").toLowerCase();
			var match = exact !== null ? name === exact : label.indexOf(term) !== -1;
			videos[j].style.display = match ? "" : "none";
			if (match) shown++;
		}
		var groups = document.querySelectorAll(".movegroup");
		for (var g = 0; g < groups.length; g++) {
			groups[g].style.display = anyVisible(groups[g], ".video") ? "" : "none";
		}
		var sections = document.querySelectorAll(".moveset, .rosterset");
		for (var k = 0; k < sections.length; k++) {
			// Roster sections stay visible when they're merely empty (no search).
			var keep = term === "" || anyVisible(sections[k], ".video, .pfp");
			sections[k].style.display = keep ? "" : "none";
		}
		var none = document.querySelector(".nomatch");
		if (none) none.hidden = term === "" || shown > 0;
		offerOtherPage(term, term !== "" && shown === 0);
	}

	function tileText(tile) {
		var img = tile.getElementsByTagName("img")[0];
		return ((img ? img.alt : "") + " | " + (tile.getAttribute("data-teams") || "")).toLowerCase();
	}

	// Home <-> Alumni: when nothing on this page matches, look at the other
	// page's tiles (downloaded once, only when needed) and offer up to 3 as
	// "Did you mean" chips linking straight to the wrestler, plus "+N more"
	// opening the other page with the same search.
	var other = document.querySelector(".othermatch"), otherTiles = null, latest = "";
	function offerOtherPage(term, wanted) {
		if (!other) return;
		latest = term;
		if (!wanted) { other.hidden = true; return; }
		if (!otherTiles) {
			otherTiles = fetch(other.getAttribute("data-other-url"))
				.then(function (r) { if (!r.ok) throw new Error("HTTP " + r.status); return r.text(); })
				.then(function (html) {
					var doc = new DOMParser().parseFromString(html, "text/html");
					return [].slice.call(doc.querySelectorAll(".pfp")).map(function (t) {
						var a = t.querySelector("a"), img = t.querySelector("img"), plate = t.querySelector(".nameplate");
						return { text: tileText(t), href: a.getAttribute("href"),
							picture: img ? img.getAttribute("src") : "", name: plate ? plate.textContent : "" };
					});
				});
			otherTiles.catch(function () { otherTiles = null; }); // try again on the next search
		}
		otherTiles.then(function (tiles) {
			if (term !== latest) return; // the search changed meanwhile
			var found = tiles.filter(function (t) { return t.text.indexOf(term) !== -1; });
			other.textContent = "";
			other.hidden = !found.length;
			if (!found.length) return;
			var where = other.getAttribute("data-other-name");
			var label = document.createElement("span");
			label.textContent = "Did you mean";
			other.appendChild(label);
			found.slice(0, 3).forEach(function (t) {
				var a = document.createElement("a");
				a.className = "othermatch-chip";
				a.href = t.href;
				var img = document.createElement("img");
				img.src = t.picture;
				img.alt = "";
				a.appendChild(img);
				a.appendChild(document.createTextNode(t.name));
				var note = document.createElement("span");
				note.className = "othermatch-where";
				note.textContent = "in " + where + " \u2192";
				a.appendChild(note);
				other.appendChild(a);
			});
			if (found.length > 3) {
				var more = document.createElement("a");
				more.className = "othermatch-more";
				more.href = other.getAttribute("data-other-url") + "?q=" + encodeURIComponent(searchInput.value.trim());
				more.textContent = "+" + (found.length - 3) + " more in " + where + " \u2192";
				other.appendChild(more);
			}
		}, function () { other.hidden = true; });
	}

	var searchInput = document.getElementById("searchInput");
	if (searchInput) {
		searchInput.addEventListener("input", function () {
			filter(searchInput.value.trim().toLowerCase());
			fitMoveLabels(); // labels that were hidden at load are fitted once shown
			// On a wrestler's page, keep the search in the address so the page as
			// filtered can be shared (replace, not push: no history entry per letter).
			var q = searchInput.value.trim();
			if (wrestlerPage) history.replaceState(null, "", location.pathname + (q ? "?q=" + encodeURIComponent(q) : "") + location.hash);
		});
		// A search passed in the address (a shared link, or "+N more"): fill the box and run it.
		var startTerm = new URLSearchParams(location.search).get("q");
		if (startTerm) {
			searchInput.value = startTerm;
			filter(startTerm.trim().toLowerCase());
		}
	}

	// ---- 2b. Fit V2 move names to the video ------------------------------
	// Like the V1 captions: a name stays on one line, shrinking as needed
	// (10.5cqw down to 7cqw, i.e. 10.5% to 7% of the video's width). A name
	// too long even then wraps onto two balanced lines, from 7.5cqw shrinking
	// to 4.5cqw at the least. The bracketed line does the same, from 5cqw,
	// but always stays clearly smaller than the name (see subSizes).
	// Sizes are in cqw, so a fit stays right at any screen width and is
	// worked out once per label (after the font has loaded).
	function fitLine(line, label, sizes, wrapSizes, maxLines) {
		var cq = label.parentNode.clientWidth / 100;
		if (line.classList.contains("manual")) return fitManual(line, label);
		line.style.whiteSpace = "nowrap";
		for (var i = 0; i < sizes.length; i++) {
			line.style.fontSize = sizes[i] + "cqw";
			if (line.scrollWidth <= label.clientWidth) return sizes[i];
		}
		line.style.whiteSpace = "";
		for (var j = 0; j < wrapSizes.length; j++) {
			line.style.fontSize = wrapSizes[j] + "cqw";
			var lineHeight = parseFloat(getComputedStyle(line).lineHeight) || wrapSizes[j] * cq * 1.05;
			var lines = Math.round(line.offsetHeight / lineHeight);
			if (line.scrollWidth <= label.clientWidth && lines <= maxLines) return wrapSizes[j];
		}
		// Still too long (near the 80-character limit): stay at the smallest
		// size and let it take a third line rather than shrink any further.
		return wrapSizes[wrapSizes.length - 1];
	}

	// Line breaks chosen in the editor (class "manual", a newline at each):
	// the lines stay as typed and may run longer than an automatic line, so
	// the text shrinks until the longest fits, from full size (7.5cqw with
	// three lines) down to 4.5cqw. The editor refuses a line too long even
	// for that, so it always fits.
	function fitManual(line, label) {
		line.style.whiteSpace = "pre";
		var sizes = line.textContent.split("\n").length > 2 ? MAIN_WRAP : MANUAL_SIZES;
		for (var i = 0; i < sizes.length; i++) {
			line.style.fontSize = sizes[i] + "cqw";
			if (line.scrollWidth <= label.clientWidth) return sizes[i];
		}
		return sizes[sizes.length - 1];
	}

	function steps(from, to) {
		var out = [];
		for (var s = from; s >= to - 0.001; s -= 0.25) out.push(Math.round(s * 100) / 100);
		return out;
	}

	var MAIN_SIZES = steps(10.5, 7), MAIN_WRAP = steps(7.5, 4.5), MANUAL_SIZES = steps(10.5, 4.5);
	var SUB_MAX = 5, SUB_RATIO = 0.55; // the bracket line is at most 55% of the name's size (V1's proportion)

	// The bracket line's sizes, given the size the name ended up at: never
	// bigger than SUB_RATIO of it, one line down to 4cqw, then wrapping down
	// to 3cqw (or the cap, if the name is so small the cap is below those).
	function subSizes(mainSize) {
		var cap = Math.min(SUB_MAX, Math.floor(mainSize * SUB_RATIO * 4) / 4);
		return { one: steps(cap, Math.min(cap, 4)), wrap: steps(Math.min(cap, 4.5), Math.min(cap, 3)) };
	}

	function fitMoveLabels() {
		var labels = document.querySelectorAll(".move-label:not([data-fit])");
		for (var i = 0; i < labels.length; i++) {
			var label = labels[i];
			if (!label.clientWidth) continue; // hidden (e.g. by search): fit later
			var main = label.querySelector(".move-main");
			var sub = label.querySelector(".move-sub");
			var mainSize = main ? fitLine(main, label, MAIN_SIZES, MAIN_WRAP, 2) : 10.5;
			if (sub) {
				var s = subSizes(mainSize);
				fitLine(sub, label, s.one, s.wrap, 2);
				if (main) {
					try { clearTails(main, sub); } catch (e) { sub.style.marginTop = ""; } // never worse than the plain tuck
				}
			}
			label.setAttribute("data-fit", "1");
		}
	}

	// The bracket line is tucked up into the space under the name, as in V1.
	// A hanging letter (g, j, p, q, y) on the name's last line can then reach
	// a tall letter or bracket below it ("Carry" over "(through"). Where one
	// touch, drop the bracket line just far enough to clear it (plus a hair);
	// labels where nothing touches keep the V1 tuck exactly.
	// Ink boxes come from the font itself (canvas measureText), placed at
	// each letter's position on the page.
	var inkCtx = null;
	function glyphBoxes(line) {
		var text = line.firstChild, boxes = [];
		if (!text || text.nodeType !== 3) return boxes;
		inkCtx = inkCtx || document.createElement("canvas").getContext("2d");
		if (!inkCtx) return boxes;
		var px = parseFloat(getComputedStyle(line).fontSize);
		inkCtx.font = '700 ' + px + 'px "Noto Sans"';
		var range = document.createRange();
		for (var i = 0; i < text.length; i++) {
			var ch = text.data.charAt(i);
			if (/\s/.test(ch)) continue;
			range.setStart(text, i);
			range.setEnd(text, i + 1);
			var r = range.getClientRects()[0];
			var m = inkCtx.measureText(ch);
			if (!r || m.fontBoundingBoxAscent === undefined) return []; // older browser: leave as is
			var base = r.top + m.fontBoundingBoxAscent;
			boxes.push({ line: Math.round(r.top), left: r.left - m.actualBoundingBoxLeft,
				right: r.left + m.actualBoundingBoxRight,
				top: base - m.actualBoundingBoxAscent, bottom: base + m.actualBoundingBoxDescent,
				hangs: m.actualBoundingBoxDescent > 0.1 * px }); // g j p q y , ; (not round letters' overshoot)
		}
		return boxes;
	}

	function clearTails(main, sub) {
		sub.style.marginTop = "";
		var upper = glyphBoxes(main), lower = glyphBoxes(sub);
		if (!upper.length || !lower.length) return;
		var lastLine = Math.max.apply(null, upper.map(function (g) { return g.line; }));
		var firstLine = Math.min.apply(null, lower.map(function (g) { return g.line; }));
		var size = parseFloat(getComputedStyle(sub).fontSize);
		var gap = 0.15 * size, push = 0; // clear of the shadow too
		upper.forEach(function (g) {
			if (g.line !== lastLine || !g.hangs) return;
			lower.forEach(function (h) {
				if (h.line === firstLine && g.right > h.left && h.right > g.left && g.bottom > h.top) {
					push = Math.max(push, g.bottom + gap - h.top);
				}
			});
		});
		if (push > 0) {
			var margin = parseFloat(getComputedStyle(sub).marginTop) || 0;
			sub.style.marginTop = ((margin + push) / size) + "em"; // em: stays right at any width
		}
	}

	// Measure with the real font: wait for it (or for it to fail) first.
	if (document.querySelector(".move-label") && document.fonts && document.fonts.load) {
		document.fonts.load('700 20px "Noto Sans"').then(fitMoveLabels, fitMoveLabels);
	} else {
		fitMoveLabels();
	}
	window.aemFitMoveLabels = fitMoveLabels; // for tests and the admin editor

	// ---- 3. Lazy video loading, pausing, reduced motion -------------------
	// Videos start with their URL in <source data-src>; the real src is set
	// only when a video is about to scroll into view (saves bandwidth).
	//
	// Loaded videos pause while off screen (saves battery; they're cached, so
	// resuming costs no bandwidth).
	//
	// Visitors who ask their device to "reduce motion" don't get autoplay:
	// each clip shows its first frame and plays/pauses on tap, click, Enter
	// or Space.
	var reduceMotion = window.matchMedia &&
		window.matchMedia("(prefers-reduced-motion: reduce)").matches;

	function loadVideo(video) {
		var sources = video.querySelectorAll("source[data-src]");
		for (var k = 0; k < sources.length; k++) {
			sources[k].src = sources[k].getAttribute("data-src");
		}
		video.load();
		video.classList.remove("lazy");
		video.dataset.loaded = "1";
	}

	function play(video) {
		var p = video.play();
		if (p && p.catch) p.catch(function () { /* autoplay refused: stays paused */ });
	}

	function tapToPlay(video) {
		video.autoplay = false;
		video.removeAttribute("autoplay");
		video.removeAttribute("poster"); // show the first frame instead of black
		video.preload = "none";
		var box = video.parentNode;
		box.classList.add("tap-to-play");
		box.setAttribute("role", "button");
		box.setAttribute("tabindex", "0");
		box.setAttribute("aria-label", "Play " + (video.getAttribute("aria-label") || "video"));
		var toggle = function () {
			if (video.dataset.loaded !== "1") loadVideo(video);
			if (video.paused) {
				play(video);
			} else {
				video.pause();
			}
		};
		video.addEventListener("play", function () {
			box.classList.add("playing");
			box.setAttribute("aria-label", "Pause " + (video.getAttribute("aria-label") || "video"));
		});
		video.addEventListener("pause", function () {
			box.classList.remove("playing");
			box.setAttribute("aria-label", "Play " + (video.getAttribute("aria-label") || "video"));
		});
		box.addEventListener("click", function (e) {
			if (e.target.closest && e.target.closest(".aem-hover")) return; // admin menus
			toggle();
		});
		box.addEventListener("keydown", function (e) {
			if (e.target !== box) return;
			if (e.key === "Enter" || e.key === " ") {
				e.preventDefault();
				toggle();
			}
		});
	}

	var observer = "IntersectionObserver" in window ? new IntersectionObserver(function (entries) {
		entries.forEach(function (entry) {
			var video = entry.target;
			if (entry.isIntersecting) {
				if (video.dataset.loaded !== "1") {
					if (reduceMotion) video.preload = "metadata"; // just enough for the first frame
					loadVideo(video);
				} else if (!reduceMotion) {
					play(video); // back on screen: resume
				}
			} else if (video.dataset.loaded === "1" && !video.paused) {
				video.pause(); // off screen
			}
		});
	}, { rootMargin: "200px 0px" }) : null; // load just before it is visible

	/** Set up the lazy videos inside `root` (the page, or new search results). */
	function watchVideos(root) {
		var found = root.querySelectorAll("video.lazy");
		for (var i = 0; i < found.length; i++) {
			if (found[i].dataset.watched === "1") continue;
			found[i].dataset.watched = "1";
			if (reduceMotion) tapToPlay(found[i]);
			if (observer) {
				observer.observe(found[i]);
			} else {
				loadVideo(found[i]); // very old browsers: load everything
			}
		}
	}

	/** Stop watching videos that are about to be removed from the page. */
	function forgetVideos(root) {
		if (!observer) return;
		var found = root.querySelectorAll("video");
		for (var i = 0; i < found.length; i++) {
			found[i].pause();
			observer.unobserve(found[i]);
		}
	}

	watchVideos(document);

	// ---- 4. Moves page: search every wrestler's moves ---------------------
	// The page downloads one index of every move (render.move_index) the
	// first time it's needed, then searches it on the device: no server work
	// per search.
	//
	// Matching: a search needs 3+ letters. Each typed word must match the
	// START of a word in the move's name, ignoring capitals, accents and
	// punctuation; spaces inside the name don't matter, so "brainbuster"
	// finds "Brain Buster" and "brain" finds "Brainbuster", but "buster"
	// doesn't.
	//
	// Exact: "Canadian Destroyer" in quotes (or the Exact switch in the box,
	// which adds and removes the quotes) matches only moves with exactly that
	// name, so "Diving Canadian Destroyer" is left out.
	//
	// Leaving things out (for comparing just a few wrestlers):
	//   -word            hides moves, wrestlers and teams with a word starting
	//                    with "word" (e.g. -avalanche)
	//   -"Exact Name"    hides that exact wrestler, team or move name
	//                    (capitals, accents and spaces still don't matter)
	//   -"Who: Move"     hides one wrestler's (or team's) move, and nobody
	//                    else's move of the same name
	// The × on a wrestler heading adds -"Exact Name"; the × on a video adds
	// -"Who: Move".
	// What's hidden is listed as chips under the box: click one to bring it
	// back, or "Clear filters" to bring everything back.
	//
	// Results are grouped by wrestler (A-Z) under their linked name; a
	// tag-team move is grouped under the team. Groups sit side by side when
	// there's room. A wrestler's Variants and Super Finishers are left out when
	// they have other matching moves, and shown when they're all they have. Videos come
	// 24 at a time ("Show more"); like every other page, a video only
	// downloads when it scrolls into view. Move names are in the videos (V1)
	// or over them (V2), so they aren't repeated as text.
	var box = document.querySelector(".movesearch");
	if (box) movesPage(box);

	function movesPage(box) {
		var MIN_LETTERS = 3, PAGE = 24, DELAY = 250;
		var input = document.getElementById("moveSearch");
		var status = box.querySelector(".movesearch-status");
		var filters = box.querySelector(".movesearch-filters");
		var results = box.querySelector(".movesearch-results");
		var more = box.querySelector(".movesearch-more");
		var suggestions = box.querySelector(".movesearch-suggestions");
		var exactBtn = box.querySelector(".movesearch-exact");
		var root = box.getAttribute("data-root") || "/";
		var data = null, loading = null, matches = [], shown = 0, timer = null;
		var lastGroup = null, lastSet = null; // where "Show more" continues

		function fold(text) {
			var s = String(text).toLowerCase();
			if (s.normalize) s = s.normalize("NFD").replace(/[\u0300-\u036f]/g, "");
			return s.replace(/[^a-z0-9]+/g, " ").trim();
		}

		/** A name ready for matching: folded, and its words joined with where each starts. */
		function words(name) {
			var list = fold(name).split(" ").filter(Boolean);
			var joined = "", starts = [];
			list.forEach(function (w) { starts.push(joined.length); joined += w; });
			return { folded: list.join(" "), joined: joined, starts: starts };
		}

		function prepare(raw) {
			return {
				people: raw.w.map(function (p) {
					return { name: p[0], path: p[1], alumni: p[2], match: words(p[0]) };
				}),
				moves: raw.m.map(function (m) {
					return { name: m[0], match: words(m[0]), version: m[1], video: m[2], who: m[3],
						team: m[4], teamMatch: m[4] ? words(m[4]) : null, secondary: m[5] === 1 };
				}),
			};
		}

		function load() {
			if (!loading) {
				loading = fetch(box.getAttribute("data-index"))
					.then(function (r) {
						if (!r.ok) throw new Error("HTTP " + r.status);
						return r.json();
					})
					.then(function (raw) { data = prepare(raw); return data; });
				loading.catch(function () { loading = null; }); // let a later search retry
			}
			return loading;
		}

		/** Does `word` match the start of a word in `w` (spaces inside ignored)? */
		function startsWord(w, word) {
			for (var i = 0; i < w.starts.length; i++) {
				if (w.joined.substr(w.starts[i], word.length) === word) return true;
			}
			return false;
		}

		/**
		 * The search box's text as terms: [{exclude, phrase, text, who?, move?}].
		 * Quoted text is one term; a leading "-" makes a term an exclusion. A
		 * quoted exclusion with ": " in it ("Kyle Fletcher: Brainbuster") is
		 * one wrestler's (or team's) move: it has `who` and `move`.
		 */
		function parse(query) {
			var terms = [], re = /(-?)(?:"([^"]*)"?|(\S+))/g, m;
			while ((m = re.exec(query))) {
				var phrase = m[2] !== undefined;
				var text = phrase ? m[2] : m[3];
				if (!m[1] && !phrase && text.charAt(0) === "-") continue; // a lone "-"
				if (!fold(text)) continue;
				var term = { exclude: m[1] === "-", phrase: phrase, text: text.trim() };
				var colon = term.text.indexOf(": ");
				if (term.exclude && phrase && colon > 0) {
					term.who = words(term.text.slice(0, colon)).joined;
					term.move = words(term.text.slice(colon + 2)).joined;
				}
				terms.push(term);
			}
			return terms;
		}

		/**
		 * The query with the exclusions dropped (all, or just one); with
		 * `onlyExclusions`, just the exclusions instead.
		 */
		function withoutExclusions(query, only, onlyExclusions) {
			return parse(query).filter(function (t) {
				if (onlyExclusions) return t.exclude;
				return !t.exclude || (only && fold(t.text) !== fold(only));
			}).map(function (t) {
				return (t.exclude ? "-" : "") + (t.phrase || /\s/.test(t.text) ? '"' + t.text + '"' : t.text);
			}).join(" ");
		}

		function hits(term, w) {
			var f = fold(term.text);
			// An exact name ignores spaces too: -"brainbuster" also hides "Brain Buster".
			return term.phrase ? w.joined === f.replace(/ /g, "") :
				f.split(" ").every(function (x) { return startsWord(w, x); });
		}

		/** Matching moves, grouped: [{sortName, team, who, moves}], A-Z. */
		function search(terms) {
			var want = [], all = [], exact = [], hide = terms.filter(function (t) { return t.exclude; });
			terms.forEach(function (t) {
				if (t.exclude) return;
				var list = fold(t.text).split(" ").filter(Boolean);
				all = all.concat(list);
				if (t.phrase) exact.push(list.join("")); // "Exact Name": the whole name, spaces ignored
				else want = want.concat(list);
			});
			var whole = all.join(" ");
			// Exact name first, then names that start with the search, then the rest (A-Z).
			function rank(m) { return m.match.folded === whole ? 0 : m.match.folded.indexOf(whole) === 0 ? 1 : 2; }
			function hidden(m, label) {
				return hide.some(function (t) {
					if (t.move !== undefined) // one wrestler's (or team's) move
						return t.move === m.match.joined && t.who === words(label).joined;
					return hits(t, m.match) || (m.teamMatch && hits(t, m.teamMatch)) ||
						m.who.some(function (i) { return hits(t, data.people[i].match); });
				});
			}
			var groups = {};
			data.moves.forEach(function (m, i) {
				if (!want.every(function (w) { return startsWord(m.match, w); })) return;
				if (!exact.every(function (x) { return m.match.joined === x; })) return;
				var label = m.team || data.people[m.who[0]].name;
				if (hidden(m, label)) return;
				var key = m.team ? "t:" + m.team + ":" + m.who.join(",") : "w:" + m.who[0];
				var g = groups[key];
				if (!g) {
					g = groups[key] = { sortName: fold(label), label: label, team: m.team, who: m.who, moves: [] };
				}
				g.moves.push({ m: m, order: [rank(m), i] });
			});
			return Object.keys(groups).map(function (k) { return groups[k]; })
				.map(function (g) {
					// Variants and Super Finishers only when there's nothing else for
					// this wrestler (or team).
					var main = g.moves.filter(function (x) { return !x.m.secondary; });
					var keep = main.length ? main : g.moves;
					g.moves = keep.sort(function (a, b) { return a.order[0] - b.order[0] || a.order[1] - b.order[1]; })
						.map(function (x) { return x.m; });
					return g;
				})
				.sort(function (a, b) { return a.sortName < b.sortName ? -1 : a.sortName > b.sortName ? 1 : 0; });
		}

		function el(tag, cls, text) {
			var e = document.createElement(tag);
			if (cls) e.className = cls;
			if (text !== undefined) e.textContent = text;
			return e;
		}

		/** An × button that hides `name` (adds -"name" to the search). */
		function excludeButton(name, what) {
			var b = el("button", "movesearch-x"); // the × is drawn in CSS, so it's truly centred
			b.type = "button";
			b.title = "Hide " + what;
			b.setAttribute("aria-label", "Hide " + what);
			b.addEventListener("click", function (e) {
				e.stopPropagation(); // not a play/pause tap on the video
				var q = withoutExclusions(input.value, name) + ' -"' + name.replace(/"/g, "") + '"';
				input.value = q.trim();
				run(input.value);
				status.focus(); // say what's shown now; the button itself is gone
			});
			return b;
		}

		function personLink(i) {
			var p = data.people[i];
			var a = el("a", "credit-name", p.name);
			a.href = root + encodeURI(p.path) + "/";
			var frag = document.createDocumentFragment();
			frag.appendChild(a);
			return frag;
		}

		function card(m, g) {
			var item = el("div", "video movesearch-item" + (m.version === 2 ? " v2" : ""));
			var video = el("video", "lazy");
			video.setAttribute("height", "400");
			video.muted = true;
			video.setAttribute("muted", "");
			video.setAttribute("autoplay", "");
			video.setAttribute("loop", "");
			video.setAttribute("playsinline", "");
			video.setAttribute("preload", "none");
			video.setAttribute("poster", "/Black_square.jpg");
			video.setAttribute("aria-label", m.name);
			var source = el("source");
			source.setAttribute("data-src", "/media/" + m.video);
			source.setAttribute("type", "video/mp4");
			video.appendChild(source);
			item.appendChild(video);
			if (m.version === 2) {
				var label = el("div", "move-label");
				label.setAttribute("aria-hidden", "true");
				var split = /^(.*\S)\s*(\([^()]*\))$/.exec(m.name);
				label.appendChild(el("span", "move-main", split ? split[1] : m.name));
				if (split) {
					label.classList.add("has-sub");
					label.appendChild(el("span", "move-sub", split[2]));
				}
				item.appendChild(label);
			}
			item.appendChild(excludeButton(g.label + ": " + m.name, g.label + "\u2019s \u201c" + m.name + "\u201d"));
			return item;
		}

		/** A team named only after its members ("Adam Cole & Bobby Fish")? */
		function isPairing(g) {
			var names = g.who.map(function (i) { return data.people[i].match.folded; });
			var parts = g.team.split(/\s*(?:&|,|\band\b)\s*/i).map(fold).filter(Boolean);
			return parts.length > 0 && parts.every(function (x) { return names.indexOf(x) >= 0; });
		}

		/**
		 * The heading above a group: the wrestler, or the team over its members,
		 * linked; a team that's just its members' names shows only the names.
		 */
		function groupHeading(g) {
			var h3 = el("h3", "movesearch-who");
			var head = el("span", "movesearch-who-name"); // one box, sat at the bottom of the h3
			h3.appendChild(head);
			if (g.team && isPairing(g)) {
				g.who.forEach(function (i, n) {
					if (n) head.appendChild(document.createTextNode(n === g.who.length - 1 ? " & " : ", "));
					head.appendChild(personLink(i));
				});
			} else if (g.team) {
				head.appendChild(el("span", "movesearch-team", g.team));
				var members = el("span", "movesearch-members");
				g.who.forEach(function (i, n) {
					if (n) members.appendChild(document.createTextNode(n === g.who.length - 1 ? " & " : ", "));
					members.appendChild(personLink(i));
				});
				head.appendChild(members);
			} else {
				head.appendChild(personLink(g.who[0]));
			}
			head.appendChild(excludeButton(g.label, g.label));
			return h3;
		}

		/**
		 * Line up the videos of groups that share a row: a team's heading has
		 * two lines (team, then members), so every heading in that row is made
		 * as tall as the tallest, with its name at the bottom.
		 */
		function alignRows() {
			var heads = [].slice.call(results.querySelectorAll(".movesearch-who"));
			heads.forEach(function (h) { h.style.minHeight = ""; });
			var rows = {};
			heads.forEach(function (h) {
				var top = Math.round(h.parentNode.getBoundingClientRect().top);
				(rows[top] = rows[top] || []).push(h);
			});
			Object.keys(rows).forEach(function (top) {
				var row = rows[top];
				if (row.length < 2) return;
				var tallest = Math.max.apply(null, row.map(function (h) { return h.offsetHeight; }));
				row.forEach(function (h) { h.style.minHeight = tallest + "px"; });
			});
		}

		function showMore() {
			var next = matches.slice(shown, shown + PAGE);
			next.forEach(function (x) {
				if (x.g !== lastGroup) { // a new wrestler: heading, then their videos
					var section = el("div", "movesearch-group");
					section.appendChild(groupHeading(x.g));
					lastSet = el("div", "videoset");
					section.appendChild(lastSet);
					results.appendChild(section);
					lastGroup = x.g;
				}
				lastSet.appendChild(card(x.m, x.g));
			});
			shown += next.length;
			more.hidden = shown >= matches.length;
			more.textContent = "Show more (" + (matches.length - shown) + " left)";
			watchVideos(results);
			fitMoveLabels();
			alignRows();
		}

		/** The "Hiding:" chips (click one to bring it back) and Clear filters. */
		function drawFilters(terms) {
			filters.textContent = "";
			var hide = terms.filter(function (t) { return t.exclude; });
			filters.hidden = !hide.length;
			if (!hide.length) return;
			filters.appendChild(el("span", "movesearch-filters-label", "Hiding:"));
			hide.forEach(function (t) {
				var chip = el("button", "movesearch-chip", t.phrase ? t.text : t.text + "\u2026");
				chip.type = "button";
				chip.title = "Show \u201c" + t.text + "\u201d again";
				chip.setAttribute("aria-label", "Show " + t.text + " again");
				chip.appendChild(el("span", "movesearch-chip-x", " \u00d7"));
				chip.addEventListener("click", function () {
					input.value = withoutExclusions(input.value, t.text);
					run(input.value);
					input.focus();
				});
				filters.appendChild(chip);
			});
			var clearAll = el("button", "movesearch-clear", "Clear filters");
			clearAll.type = "button";
			clearAll.addEventListener("click", function () {
				input.value = withoutExclusions(input.value);
				run(input.value);
				input.focus();
			});
			filters.appendChild(clearAll);
		}

		/** The Exact switch is on when everything searched for is in quotes. */
		function syncExact(terms) {
			if (!exactBtn) return;
			var wanted = terms.filter(function (t) { return !t.exclude; });
			exactBtn.setAttribute("aria-pressed", String(!!wanted.length && wanted.every(function (t) { return t.phrase; })));
		}

		/** Exact on: the searched words become one "quoted" name; off: the quotes go. */
		function toggleExact() {
			var terms = parse(input.value);
			var wanted = terms.filter(function (t) { return !t.exclude; });
			var on = exactBtn.getAttribute("aria-pressed") !== "true";
			var text = wanted.map(function (t) { return t.text; }).join(" ");
			var rest = withoutExclusions(input.value, null, true);
			input.value = ((text ? (on ? '"' + text + '"' : text) : "") + (rest ? " " + rest : "")).trim();
			exactBtn.setAttribute("aria-pressed", String(on));
			if (text) run(input.value);
			input.focus();
		}

		function setStatus(text) {
			status.textContent = text;
			status.hidden = !text;
		}

		function run(query, push) {
			var q = query.trim();
			if (push !== false) {
				var url = location.pathname + (q ? "?q=" + encodeURIComponent(q) : "");
				history.replaceState(null, "", url);
			}
			forgetVideos(results);
			results.textContent = "";
			matches = [];
			shown = 0;
			lastGroup = lastSet = null;
			more.hidden = true;
			if (suggestions) suggestions.hidden = !!q; // they've chosen; clear the box to see them again
			var terms = parse(q);
			drawFilters(terms);
			syncExact(terms);
			var letters = terms.filter(function (t) { return !t.exclude; })
				.map(function (t) { return fold(t.text).replace(/ /g, ""); }).join("");
			if (letters.length < MIN_LETTERS) {
				setStatus("Type at least 3 letters of a move's name.");
				return;
			}
			setStatus("Searching\u2026");
			load().then(function () {
				if (input.value.trim() !== q) return; // the search changed meanwhile
				var groups = search(terms);
				matches = [];
				groups.forEach(function (g) {
					g.moves.forEach(function (m) { matches.push({ g: g, m: m }); });
				});
				// Wrestlers counts everyone who does a shown move, solo or in a team
				// (once each); tag teams counts the teams.
				var people = {}, teams = 0;
				groups.forEach(function (g) {
					g.who.forEach(function (i) { people[i] = true; });
					if (g.team) teams++;
				});
				var n = matches.length, who = Object.keys(people).length;
				var wanted = terms.filter(function (t) { return !t.exclude; });
				var isExact = wanted.length && wanted.every(function (t) { return t.phrase; });
				var shownQuery = "\u201c" + wanted.map(function (t) { return t.text; }).join(" ") + "\u201d" +
					(isExact ? " exactly" : "");
				setStatus(n ? n + (n === 1 ? " move" : " moves") + " from " + who + (who === 1 ? " wrestler" : " wrestlers") +
					(teams ? " and " + teams + (teams === 1 ? " tag team" : " tag teams") : "") +
					" match " + shownQuery + "." : "No moves match " + shownQuery + ".");
				showMore();
			}, function () {
				setStatus("The move list couldn't be loaded. Check your connection and try again.");
			});
		}

		input.addEventListener("input", function () {
			clearTimeout(timer);
			timer = setTimeout(function () { run(input.value); }, DELAY);
		});
		more.addEventListener("click", showMore);
		if (exactBtn) exactBtn.addEventListener("click", toggleExact);
		var resizing = null;
		window.addEventListener("resize", function () {
			cancelAnimationFrame(resizing);
			resizing = requestAnimationFrame(alignRows);
		});
		box.querySelectorAll(".suggestion").forEach(function (a) {
			a.addEventListener("click", function (e) {
				e.preventDefault();
				input.value = a.textContent;
				run(input.value);
			});
		});
		var start = new URLSearchParams(location.search).get("q");
		if (start) {
			input.value = start;
			run(start, false);
		}
	}
})();
