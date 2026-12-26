// ==UserScript==
// @name         gnfj import
// @namespace    gnfj
// @version      0.6
// @description  Send or bookmark the job page you're viewing in your gnfj.
// @match        https://www.elempleo.com/cr/ofertas-trabajo/*
// @match        https://cr.computrabajo.com/*
// @match        https://www.buscojobs.cr/*
// @match        https://www.indeed.com/*
// @match        https://cr.indeed.com/*
// @match        https://www.linkedin.com/*
// @grant        GM_xmlhttpRequest
// @grant        GM_getValue
// @grant        GM_setValue
// @grant        GM_registerMenuCommand
// @connect      localhost
// @connect      *
// ==/UserScript==

// Reads only the page you opened; it never follows links or crawls. A site is supported
// by a selector extractor below, or by schema.org JobPosting data if the page has it.
// To add a site: add an @match line, and an extractor if it has no JobPosting data.
//
// "★ Save to gnfj" saves the job with status "saved". On SCRAPED sites that's the full job;
// elsewhere (Indeed, LinkedIn, whose terms forbid scraping) it stores only the URL, the
// job id from the URL, and a title you confirm. Page content isn't read.

(function () {
  "use strict";

  // Where your gnfj is. A gnfj serving this script fills in its own address (so installing it
  // from the gnfj you use sends jobs there); Tampermonkey's menu > "Set gnfj address…" changes it.
  const DEFAULT_GNFJ = "http://localhost:8002";
  const gnfj = () => GM_getValue("gnfj", DEFAULT_GNFJ);
  GM_registerMenuCommand("Set gnfj address…", () => {
    const address = prompt("gnfj address, e.g. https://gnfj.example.com", gnfj());
    if (address) GM_setValue("gnfj", address.trim().replace(/\/+$/, ""));
  });
  const SOURCES = { "www.elempleo.com": "elempleo", "cr.computrabajo.com": "computrabajo",
                    "www.buscojobs.cr": "buscojobs", "www.indeed.com": "indeed",
                    "cr.indeed.com": "indeed", "www.linkedin.com": "linkedin" };
  const SCRAPED = ["www.elempleo.com", "cr.computrabajo.com", "www.buscojobs.cr"];
  const MONTHS = { ene: 0, feb: 1, mar: 2, abr: 3, may: 4, jun: 5,
                   jul: 6, ago: 7, sep: 8, oct: 9, nov: 10, dic: 11 };

  const text = (sel) => (document.querySelector(sel)?.innerText || "").trim();
  const htmlToText = (html) =>
    new DOMParser().parseFromString(html || "", "text/html").body.innerText.trim();

  // "Publicado 11 Nov 2026" -> ISO date, or null
  function spanishDate(s) {
    const m = s.match(/(\d{1,2})\s+([A-Za-z]{3})[a-z]*\.?\s+(\d{4})/);
    if (!m || !(m[2].toLowerCase() in MONTHS)) return null;
    return new Date(Date.UTC(+m[3], MONTHS[m[2].toLowerCase()], +m[1])).toISOString();
  }

  const EXTRACTORS = {
    "www.elempleo.com": () => {
      const id = location.pathname.match(/\/(\d+)\/?$/)?.[1];
      const title = text(".js-jobOffer-title");
      if (!id || !title) return null;
      const salary = text(".js-joboffer-salary");
      const body = text(".description-block");
      return {
        external_id: id, title, company: text(".js-company-name"),
        location: [text(".js-joboffer-city"), "Costa Rica"].filter(Boolean).join(", "),
        description: (salary ? `Salary: ${salary}\n\n` : "") + body,
        posted_at: spanishDate(text(".js-publish-date")),
      };
    },
  };

  function fromJobPosting() {
    const nodes = [];
    for (const s of document.querySelectorAll('script[type="application/ld+json"]')) {
      try {
        const d = JSON.parse(s.textContent);
        nodes.push(...[d].flat().flatMap((x) => x["@graph"] || [x]));
      } catch (e) { /* malformed block; skip it */ }
    }
    const j = nodes.find((n) => [n["@type"]].flat().includes("JobPosting"));
    if (!j) return null;
    const places = [j.jobLocation].flat().filter(Boolean).map((l) => {
      const a = l.address || {};
      const country = typeof a.addressCountry === "object" ? a.addressCountry.name : a.addressCountry;
      return [a.addressLocality, a.addressRegion, country].filter(Boolean).join(", ");
    });
    const id = j.identifier?.value || j.identifier || location.pathname;
    return {
      external_id: String(id), title: j.title || "",
      company: j.hiringOrganization?.name || "",
      location: places.join("; "),
      remote: j.jobLocationType === "TELECOMMUTE" ? true : null,
      description: htmlToText(j.description),
      posted_at: j.datePosted ? new Date(j.datePosted).toISOString() : null,
    };
  }

  function extract() {
    const job = (EXTRACTORS[location.host] || (() => null))() || fromJobPosting();
    if (!job || !job.title) return null;
    return { source: SOURCES[location.host] || location.host,
             url: location.href.split("#")[0], ...job };
  }

  // Job id and canonical URL from the address bar only (sites with no scraping).
  const URL_IDS = {
    "www.linkedin.com": (u) => {
      const id = u.pathname.match(/\/jobs\/view\/(?:[^/]*?-)?(\d+)/)?.[1]
        || u.searchParams.get("currentJobId");
      return id && [id, `https://www.linkedin.com/jobs/view/${id}/`];
    },
    "www.indeed.com": (u) => {
      const id = u.searchParams.get("jk") || u.searchParams.get("vjk");
      return id && [id, `${u.origin}/viewjob?jk=${id}`];
    },
  };
  URL_IDS["cr.indeed.com"] = URL_IDS["www.indeed.com"];

  function bookmarkFromUrl() {
    const u = new URL(location.href);
    const [id, url] = (URL_IDS[location.host] || ((v) => [v.pathname + v.search, v.href]))(u)
      || [];
    if (!id) return null;
    const guess = document.title.replace(/\s*[|\-–]\s*(LinkedIn|Indeed(\.com)?)\s*$/i, "")
      .replace(/^\(\d+\)\s*/, "");  // LinkedIn's "(3) " notification count
    const title = prompt("Bookmark in gnfj as (title, company):", guess);
    if (!title) return undefined;  // cancelled
    return { source: SOURCES[location.host] || location.host, external_id: id, title, url };
  }

  // Errors show in red on the button, in full in its tooltip and the console.
  function report(button, message, ok) {
    button.textContent = message.length > 60 ? message.slice(0, 57) + "…" : message;
    button.title = message;
    button.style.background = ok ? "#1c1c1e" : "#b42318";
    (ok ? console.log : console.error)("[gnfj]", message);
  }

  // FastAPI errors: {"detail": "..."} or {"detail": [{"loc": [...], "msg": "..."}]}
  function errorDetail(r) {
    try {
      const d = JSON.parse(r.responseText).detail;
      return Array.isArray(d) ? d.map((e) => `${e.loc.slice(1).join(".")}: ${e.msg}`).join("; ")
                              : String(d);
    } catch (e) {
      return r.responseText.slice(0, 200) || r.statusText;
    }
  }

  function post(job, button, done) {
    report(button, "gnfj: sending…", true);
    GM_xmlhttpRequest({
      method: "POST", url: `${gnfj()}/api/listings`, data: JSON.stringify([job]), timeout: 10000,
      headers: { "Content-Type": "application/json" },
      onload: (r) => {
        if (r.status === 401) {  // gnfj wants a signed-in user; the browser sends its cookie
          report(button, `gnfj: sign in at ${gnfj()} first, then try again`, false);
          return;
        }
        if (r.status !== 200) {
          report(button, `gnfj error ${r.status}: ${errorDetail(r)}`, false);
          return;
        }
        let res;
        try {
          res = JSON.parse(r.responseText);
        } catch (e) {
          report(button, `gnfj: unreadable reply: ${r.responseText.slice(0, 100)}`, false);
          return;
        }
        if (res.received !== 1) {
          report(button, `gnfj: server took ${res.received} jobs, expected 1`, false);
        } else if (job.status && res.saved !== 1) {  // e.g. a server too old to know statuses
          report(button, "gnfj: job stored but not marked saved; restart ./gnfj", false);
        } else {
          report(button, done(res), true);
        }
      },
      onerror: () => report(button, `gnfj: can't reach ${gnfj()}; is it running?`, false),
      ontimeout: () => report(button, `gnfj: no reply from ${gnfj()} in 10s`, false),
    });
  }

  function send(button) {
    const job = extract();
    if (!job) {
      report(button, "gnfj: no job data on this page", false);
      return;
    }
    post(job, button, (res) => (res.new ? "gnfj: added ✓" : "gnfj: updated ✓"));
  }

  function bookmark(button) {
    const job = SCRAPED.includes(location.host) ? extract() : bookmarkFromUrl();
    if (job === undefined) return;
    if (!job) {
      report(button, "★ no job id in this page's URL", false);
      return;
    }
    post({ ...job, status: "saved" }, button, () => "★ saved in gnfj");
  }

  const bar = document.createElement("div");
  Object.assign(bar.style, { position: "fixed", right: "16px", bottom: "16px",
                             zIndex: 2147483647, display: "flex", gap: "8px" });
  function addButton(label, onClick) {
    const b = document.createElement("button");
    b.textContent = label;
    Object.assign(b.style, {
      padding: "8px 12px", font: "14px system-ui, sans-serif", borderRadius: "6px",
      border: "1px solid #888", background: "#1c1c1e", color: "#f2f2f7", cursor: "pointer",
    });
    b.addEventListener("click", () => onClick(b));
    bar.appendChild(b);
  }
  if (SCRAPED.includes(location.host)) addButton("→ gnfj", send);
  addButton("★ Save to gnfj", bookmark);
  document.body.appendChild(bar);
})();
