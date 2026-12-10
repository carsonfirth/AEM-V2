/*
 * site.js: the only script on public pages. It replaces V1's inline scripts:
 *
 *   1. Sticky navigation bar once it scrolls out of view.
 *   2. Search box: on the home/alumni pages it filters wrestler tiles by
 *      name; on a wrestler page it filters videos by move name.
 *   3. Lazy video loading: each <video> starts with its URL in
 *      <source data-src>, and the real src is only set when the video is
 *      about to scroll into view. This keeps bandwidth (and cost) down.
 *
 * No data is fetched from any API: everything is already in the HTML.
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

	function filter(term) {
		var shown = 0;
		var tiles = document.getElementsByClassName("pfp");
		for (var i = 0; i < tiles.length; i++) {
			var img = tiles[i].getElementsByTagName("img")[0];
			var text = (img ? img.alt : "") + " | " + (tiles[i].getAttribute("data-teams") || "");
			var hit = text.toLowerCase().indexOf(term) !== -1;
			tiles[i].style.display = hit ? "" : "none";
			if (hit) shown++;
		}
		var videos = document.getElementsByClassName("video");
		for (var j = 0; j < videos.length; j++) {
			var video = videos[j].querySelector("video");
			var label = (video ? (video.getAttribute("aria-label") || "") : "") + " | " +
				(videos[j].getAttribute("data-team") || "");
			label = label.toLowerCase();
			var match = label.indexOf(term) !== -1;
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
	}

	var searchInput = document.getElementById("searchInput");
	if (searchInput) {
		searchInput.addEventListener("input", function () {
			filter(searchInput.value.trim().toLowerCase());
			fitMoveLabels(); // labels that were hidden at load are fitted once shown
		});
	}

	// ---- 2b. Fit V2 move names to the video ------------------------------
	// Like the V1 captions: a name stays on one line, shrinking as needed
	// (10.5cqw down to 7cqw, i.e. 10.5% to 7% of the video's width). A name
	// too long even then wraps onto two balanced lines, from 7.5cqw shrinking
	// to 4.5cqw at the least. The bracketed line does the same, from 6cqw,
	// but always stays clearly smaller than the name (see subSizes).
	// Sizes are in cqw, so a fit stays right at any screen width and is
	// worked out once per label (after the font has loaded).
	function fitLine(line, label, sizes, wrapSizes, maxLines) {
		var cq = label.parentNode.clientWidth / 100;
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

	function steps(from, to) {
		var out = [];
		for (var s = from; s >= to - 0.001; s -= 0.25) out.push(Math.round(s * 100) / 100);
		return out;
	}

	var MAIN_SIZES = steps(10.5, 7), MAIN_WRAP = steps(7.5, 4.5);
	var SUB_MAX = 6, SUB_RATIO = 0.7; // the bracket line is at most 70% of the name's size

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
			}
			label.setAttribute("data-fit", "1");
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
	var videos = Array.prototype.slice.call(document.querySelectorAll("video.lazy"));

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

	if (reduceMotion) {
		videos.forEach(function (video) {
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
		});
	}

	if ("IntersectionObserver" in window) {
		var observer = new IntersectionObserver(function (entries) {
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
		}, { rootMargin: "200px 0px" }); // load just before it is visible
		videos.forEach(function (v) { observer.observe(v); });
	} else {
		videos.forEach(loadVideo); // very old browsers: load everything
	}
})();
