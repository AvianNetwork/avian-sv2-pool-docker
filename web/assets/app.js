/* The stats page's behaviour, served from this container at /assets/app.js.
 *
 * Kept here rather than inline in web/app.py so the Content-Security-Policy
 * can say script-src 'self' instead of 'unsafe-inline'. Loaded at the end of
 * the body, as the inline version was, so every element it looks up has
 * already been parsed and it needs no defer and no load event.
 *
 * Every value out of /api/stats goes through esc() before it reaches
 * innerHTML. A worker label is whatever a miner put in --sv2-user, so it is
 * attacker-supplied text on an operator's own page.
 */

const fmt = (n) => {
  if (!isFinite(n) || n <= 0) return "0";
  const units = ["H/s", "kH/s", "MH/s", "GH/s", "TH/s"];
  let i = 0;
  while (n >= 1000 && i < units.length - 1) { n /= 1000; i++; }
  return n.toFixed(i === 0 ? 0 : 2) + " " + units[i];
};
const dur = (s) => {
  if (s < 60) return s + "s";
  if (s < 3600) return Math.floor(s / 60) + "m " + (s % 60) + "s";
  if (s < 86400) return Math.floor(s / 3600) + "h " + Math.floor((s % 3600) / 60) + "m";
  return Math.floor(s / 86400) + "d " + Math.floor((s % 86400) / 3600) + "h";
};
const esc = (s) => String(s).replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const sectionLinks = [...document.querySelectorAll('.section-nav a')];
function updateSectionNav() {
  const visible = sectionLinks.filter((link) => !link.hidden);
  let current = visible[0];
  for (const link of visible) {
    const section = document.getElementById(link.hash.slice(1));
    if (section && section.getBoundingClientRect().top <= innerHeight / 3) current = link;
  }
  for (const link of sectionLinks) {
    const active = link === current;
    link.classList.toggle('is-active', active);
    if (active) link.setAttribute('aria-current', 'location');
    else link.removeAttribute('aria-current');
  }
}
addEventListener('scroll', updateSectionNav, { passive: true });
updateSectionNav();

/* The sections that can be empty, and the one time their emptiness is not
 * worth printing.
 *
 * While the node catches up there is no pool to read, so the charts, the
 * miner tables and the block list are empty together, and each of them
 * explains its own absence: three explanations in a column for the single
 * reason the banner above them has already given. So while the banner is a
 * wait rather than a fault, a section with nothing in it is hidden, and the
 * banner says so, because a page that quietly loses half its headings is a
 * different kind of confusing.
 *
 * Only while waiting. An empty miner table on a pool that is up is a fact
 * about the pool, and hiding it would be hiding the news.
 */
const WAITABLE = ["panel-history", "panel-activity", "panel-blocks"];
// Empty until a renderer says otherwise, which is as true before the first
// response arrives as it is during a sync.
const emptySections = new Set(WAITABLE);
let bannerText = "";
let bannerWaiting = false;

function showBanner(text, waiting) {
  bannerText = text;
  bannerWaiting = waiting;
  drawSections();
}

function panelFilled(id, filled) {
  if (filled) emptySections.delete(id); else emptySections.add(id);
  drawSections();
}

/* Each panel's own timer calls this as its data arrives, so the three of
   them and the banner all go through one place rather than four halves of a
   decision racing each other. */
function drawSections() {
  let hidden = 0;
  for (const id of WAITABLE) {
    const panel = document.getElementById(id);
    if (!panel) continue;
    panel.hidden = bannerWaiting && emptySections.has(id);
    const link = document.querySelector(`.section-nav a[href="#${id}"]`);
    if (link) link.hidden = panel.hidden;
    if (panel.hidden) hidden++;
  }
  updateSectionNav();
  const err = document.getElementById("error");
  if (!err) return;
  err.textContent = bannerText
    + (hidden ? " Sections with nothing in them yet are hidden." : "");
  err.className = bannerWaiting ? "waiting" : "";
}

/* The chain's own explorer, where a hash on this page can be checked
 * against something that is not this page.
 *
 * app.py decides whether there is one and puts it on <html data-explorer>:
 * empty on a test chain, where a public explorer would be showing a
 * different chain and every height here would be missing from it. Empty
 * means the same text with no link rather than a link that goes nowhere.
 *
 * `inner` is already-escaped HTML, because every caller has something to say
 * about how its own text is cut short.
 */
const EXPLORER = document.documentElement.dataset.explorer || "";

function explored(kind, id, inner) {
  if (!EXPLORER || id === undefined || id === null || id === "") return inner;
  return `<a href="${esc(EXPLORER)}/${esc(kind)}/${esc(id)}" target="_blank"
    rel="noopener noreferrer">${inner}</a>`;
}

document.querySelectorAll('.copy-command').forEach((button) => {
  button.hidden = false;
  button.addEventListener('click', async () => {
    const hint = button.closest('.mining-hint');
    const code = hint.querySelector('code');
    const status = hint.querySelector('.copy-status');
    clearTimeout(button.copyStatusTimer);
    let copied = false;
    if (navigator.clipboard && window.isSecureContext) {
      try {
        await navigator.clipboard.writeText(code.textContent);
        copied = true;
      } catch (error) {}
    }
    if (!copied) {
      try {
        const selection = window.getSelection();
        const range = document.createRange();
        range.selectNodeContents(code);
        selection.removeAllRanges();
        selection.addRange(range);
        copied = document.execCommand('copy');
        if (copied) selection.removeAllRanges();
      } catch (error) {}
    }
    status.textContent = copied ? 'Copied.' : 'Select the command and copy it manually.';
    status.classList.toggle('copied', copied);
    if (copied) button.copyStatusTimer = setTimeout(() => { status.textContent = ''; }, 3000);
  });
});

const algorithmViews = new Map();
const algoContainer = document.getElementById("algos");

/* A worker that chose to leave part of its own reward here.
 *
 * Two states and they are not the same fact. donation_bp is what the worker
 * asked for in its user_identity; donation_paid is whether there is an
 * operator address to send it to. With none set the pool pays the worker
 * everything and logs the offer, which until now was the only place it was
 * ever mentioned: the page showed a miner donating and a miner not donating
 * identically, and the operator could not see that somebody was trying.
 */
function donationMark(channel) {
  const bp = Number(channel.donation_bp || 0);
  if (!(bp > 0)) return "";
  const percent = (bp / 100).toFixed(2);
  const paid = Boolean(channel.donation_paid);
  const said = paid
    ? `Donating ${percent}% of its own block reward to the operator address.`
    : `Offered ${percent}%, but no donation address is set here, so this `
      + `worker keeps the lot.`;
  return ` <svg class="icon donation${paid ? "" : " unpaid"}" role="img"
    ><title>${esc(said)}</title><use href="#icon-gift"></use></svg>`;
}

/* A share of a block, as a reader would say it. Plain text, escaped by its
 * caller like everything else that reaches the page.
 *
 * Over one means the worker has already done more work in a single share
 * than a block costs, which is what finding one looks like from here.
 */
function blockShare(share) {
  if (share >= 10) return Math.round(share) + "x";
  if (share >= 1) return share.toFixed(1) + "x";
  const percent = share * 100;
  if (percent >= 1) return percent.toFixed(0) + "%";
  if (percent >= 0.1) return percent.toFixed(1) + "%";
  return "<0.1%";
}

/* How close this worker has come to a block.
 *
 * best_share_hashes is what its best share stood for; hashes_per_block is
 * what a block costs at the target in force now. Dividing them is the number
 * a solo miner is actually asking about, and the one thing the pool could
 * not say until it reported either of them.
 *
 * Against the current target, not the one in force when the share was found.
 * Avian retargets every block, so a frozen comparison would drift from what
 * it claims to mean, and "how close am I" is a question about now.
 *
 * Both fields are read as possibly absent, because a pool older than them
 * answers everything else on this page perfectly well.
 */
function bestShare(channel, algorithm) {
  const hashes = Number(channel.best_share_hashes);
  const block = Number(algorithm.hashes_per_block);
  if (!(hashes > 0)) return "";
  const hash = String(channel.best_share || "");
  const seen = hash ? ` Hash ${hash.slice(0, 16)}…` : "";
  if (!(block > 0)) {
    const why = `No template yet, so there is nothing to measure this`
      + ` against.${seen}`;
    return `<span class="note" title="${esc(why)}">?</span>`;
  }
  const shown = blockShare(hashes / block);
  // "94x what a block costs" against "6% of what a block costs": the
  // multiple takes no preposition and the fraction does.
  const costs = shown.endsWith("x") ? "what" : "of what";
  const said = `Its best share was worth ${shown} ${costs} a block costs at`
    + ` the network's current target.${seen}`;
  return `<span title="${esc(said)}">${esc(shown)}</span>`;
}

/* Shares a minute as they have actually arrived, with the cadence the pool
 * was aiming for when it chose this channel's target.
 *
 * That second number cannot be worked out from the miner's side: the target
 * it is handed says nothing about the rate it was chosen for, so a worker
 * whose target is too hard or too easy has had no way to tell.
 */
function shareRate(channel) {
  const seconds = Number(channel.connected_seconds || 0);
  if (!(seconds > 0)) return "";
  const observed = Number(channel.accepted || 0) / seconds * 60;
  const expected = Number(channel.expected_shares_per_minute);
  const said = expected > 0
    ? `The pool sized this channel's target for ${expected.toFixed(1)}`
      + ` shares a minute.`
    : `What the target was sized for is not reported by this pool.`;
  return `<span title="${esc(said)}">${observed.toFixed(1)}</span>`;
}

/* The estimate, marked while it is still only an opening guess.
 *
 * estimate_stable is the pool saying whether the number rests on enough
 * shares to read as a measurement. A rate from four shares and a rate from
 * four hundred print identically otherwise, and the first is what a miner
 * sees just after connecting, when it is deciding whether anything is wrong.
 */
function estimated(channel) {
  const rate = fmt(channel.estimated_hashrate);
  if (channel.estimate_stable !== false) return esc(rate);
  const why = `Still settling: too few shares so far for this to be more`
    + ` than an opening guess.`;
  return `<span class="note" title="${esc(why)}">~${esc(rate)}</span>`;
}

/* Where a channel's blocks go.
 *
 * An address channel shows the prefix the pool published and nothing more:
 * enough for a miner to recognise its own row, not enough to publish where
 * everyone is paid. A descriptor channel shows the prefix of the extended
 * key, which is the thing that stays the same from one block to the next,
 * and says in the tooltip which address the next block will pay and where
 * in the sequence it sits. That one is shown whole: it is used once and
 * names no other address, and the miner wants to recognise it when the
 * block lands.
 *
 * Older pools send no payout_derived at all, and that reads as false here,
 * which is right: every channel on such a pool pays an address.
 */
function paysCell(channel) {
  const prefix = esc(channel.payout_prefix || "");
  if (!channel.payout_derived) return `${prefix}&hellip;`;
  const next = String(channel.payout_next || "");
  const index = Number(channel.payout_index) || 0;
  const why = next
    ? `A fresh address for every block, derived from this extended key.`
      + ` The next block pays ${next}, index ${index} under the descriptor.`
    : `A fresh address for every block, derived from this extended key.`;
  return `<span title="${esc(why)}">${prefix}&hellip; <span class="note">per block</span></span>`;
}

/* What the miner said it is running, when it said anything.
 *
 * Two fields on the wire and one column here. The version is what differs
 * between rows, so that is the cell; the vendor goes in the tooltip, because
 * a column repeating the same miner's name down every row costs width and
 * tells nobody anything.
 *
 * Empty stays empty. Every miner built before the pool started reading these
 * fields sends nothing, and that is an ordinary worker rather than an
 * unknown one: printing "unknown" would be inventing a fact about it.
 *
 * It is a claim, not a finding, which the tooltip says. The pool cannot
 * check it, and this is the same page that derives a channel's target from
 * another thing the same miner declared about itself.
 */
function minerBuild(channel) {
  const vendor = String(channel.vendor || "").trim();
  const build = String(channel.firmware || "").trim();
  if (!vendor && !build) return "";
  // A build string that already begins with the vendor is not made clearer
  // by printing the vendor in front of it again, and the one this pool
  // mostly sees does: a user agent names the software before its version.
  // Only a miner whose two fields say different things gets both.
  const said = !build ? vendor
    : build.startsWith(vendor) ? build
    : `${vendor} ${build}`;
  const why = `${said}, as the miner declared it when it connected. Nothing`
    + ` here is checked by the pool.`;
  return `<span class="note" title="${esc(why)}">${esc(said)}</span>`;
}

/* How long a block should take this channel at the rate it is managing.
 *
 * What a block costs over what the channel is doing, and both of those are
 * already on the payload: hashes_per_block from the target the pool judges
 * blocks by, estimated_hashrate from the shares that have actually arrived.
 * Nothing here asks the pool for anything it does not publish.
 *
 * The miner prints its own block TTF from the nBits in the header it was
 * handed, which is the same arithmetic over a different hashrate: its own
 * scanhash counter, for the one process it is running. This is the pool's
 * measurement of what reached it, so a rig whose miner is reporting a rate
 * it is not actually delivering shows the difference here.
 *
 * A mean and not a countdown. Finding a block is memoryless, so the wait
 * does not shorten by waiting and this figure is as true an hour in as it
 * was at the start. The tooltip says so, with the median beside it, because
 * a miner watching a mean elapse with nothing to show for it is the moment
 * somebody concludes the pool is broken.
 */
function timeToBlock(channel, algorithm) {
  const block = Number(algorithm.hashes_per_block);
  const rate = Number(channel.estimated_hashrate);
  if (!(rate > 0)) return "";
  if (!(block > 0)) {
    const why = `No template yet, so what a block costs is not known.`;
    return `<span class="note" title="${esc(why)}">?</span>`;
  }
  const seconds = block / rate;
  const shown = dur(Math.round(seconds));
  // 0.693 of the mean, since the wait is exponential and the median is
  // where half of them have landed.
  const half = dur(Math.round(seconds * Math.LN2));
  const said = `One block every ${shown} on average at this rate. An average`
    + ` and not a countdown: half arrive inside ${half}, and one in twenty`
    + ` takes more than three times the average.`;
  // Inherits whatever the estimate is worth, being that number divided into
  // a constant. Marking one and not the other would be a lie by omission.
  if (channel.estimate_stable === false) {
    const settling = `${said} Still settling, so the rate behind it is an`
      + ` opening guess.`;
    return `<span class="note" title="${esc(settling)}">~${esc(shown)}</span>`;
  }
  return `<span title="${esc(said)}">${esc(shown)}</span>`;
}

/* What this connection has found, with the worker's total behind it.
 *
 * The pool counts blocks per channel, and a channel is one connection. A rig
 * that drops and comes back gets a new channel whose counter starts at zero.
 * That is the figure in the cell, because it is the one that belongs to the
 * row: shares, rejected, best and uptime beside it are all this connection's
 * too, and a block count on a different scope from its neighbours read as
 * the odd one out. A rig up for sixteen minutes showing 1786 blocks is a
 * number about some other, longer stretch of time than the row it sits in.
 *
 * The cost is the one the per-worker figure was first put here to avoid: a
 * rig on its forty-sixth channel shows four of its twelve, and six an hour
 * before that, which can read as a count going backwards. So the total has
 * not gone anywhere. It is in the tooltip, and the tooltip says what the
 * cell is and why it restarts.
 *
 * A miner, for the total, is an address and not a name. The worker label is
 * whatever somebody typed into their config, so two strangers can share one,
 * and a total keyed on the label would hand each of them the other's blocks.
 * On a solo pool that is the worst thing this could get wrong, so the key is
 * the payout prefix this row already prints beside the name.
 *
 * The total comes from the sampler's record, which differences the pool's
 * counters and treats one that went backwards as a reconnect, keeping what
 * it had already counted. That record is what the charts are drawn from;
 * this is the same number summed over the whole of it rather than over the
 * window the reader picked, because the chart window is a question about
 * rates and this is not.
 *
 * Two things the tooltip is honest about. The total covers what the sampler
 * has kept rather than all time, which is the retention and not the life of
 * the pool. And the record is behind by up to the sampler's interval plus
 * this page's, which is under a minute, so the total is never printed lower
 * than the connection's own count: a block this channel has just found is
 * the worker's as well, whether or not the record has caught up with it.
 */
function blocksFound(channel, algorithm) {
  const label = String(channel.worker || "");
  const here = Number(channel.blocks_submitted) || 0;
  const scope = `Blocks found on this connection, which starts again at zero`
    + ` each time the miner reconnects.`;
  // No record yet. The page has been open for less than one history fetch.
  // The cell does not depend on it, so only the tooltip goes without.
  if (!historySeen) {
    return `<span title="${esc(scope + " The worker's total across every"
      + " connection has not been read yet.")}">${esc(here)}</span>`;
  }
  // Matched on who the channel pays as well as what it calls itself. A
  // worker name is whatever a miner typed, so two strangers can type the
  // same one, and matching on the label alone would show each of them the
  // other's blocks. The address is what tells them apart, and its prefix is
  // already in the PAYS column of this same row.
  const pays = String(channel.payout_prefix || "");
  const row = (historySeen.workers || []).find((w) =>
    w.algorithm === algorithm.algorithm && String(w.worker || "") === label
    && String(w.payout || "") === pays);
  const total = Math.max(row ? Number(row.blocks) || 0 : 0, here);
  const said = `${scope} Across every time it has connected,`
    + ` ${label || "this worker"} has found ${total} on`
    + ` ${algorithm.algorithm} paying ${pays}…, as far back as the pool's`
    + ` record goes. That total is counted against the address and not the`
    + ` name, so another miner using the same worker name is not in it, and`
    + ` it can be up to a minute behind.`;
  return `<span title="${esc(said)}">${esc(here)}</span>`;
}

function renderAlgorithm(view) {
  const algorithm = view.data;
  const query = view.search.value.trim().toLowerCase();
  const channels = (algorithm.channels || []).filter((channel) =>
    String(channel.worker || "").toLowerCase().includes(query)
  ).sort((left, right) => Number(left.id) - Number(right.id));
  const pageSize = Number(view.pageSize.value);
  const pages = Math.max(1, Math.ceil(channels.length / pageSize));
  view.page = Math.min(view.page, pages - 1);
  const start = view.page * pageSize;
  const visible = channels.slice(start, start + pageSize);

  view.status.innerHTML = algorithm.upstream_connected
    ? '<span class="ok">node connected</span>'
    : '<span class="bad">node unreachable, blocks cannot be forwarded</span>';
  view.tip.innerHTML = algorithm.mining_on
    ? "tip " + explored("block", algorithm.mining_on,
                        esc(algorithm.mining_on.slice(0, 16)) + "&hellip;")
    : 'no template yet';
  view.body.innerHTML = visible.length
    ? visible.map((c) => `<tr>
        <td class="num">${esc(c.id)}</td>
        <td>${esc(c.worker || "") || "<span class='note'>(none)</span>"}${donationMark(c)}</td>
        <td>${paysCell(c)}</td>
        <td class="hide-narrow">${c.extended ? "extended" : "standard"}</td>
        <td class="hide-narrow">${minerBuild(c)}</td>
        <td class="num">${esc(c.accepted)}</td>
        <td class="num">${esc(c.rejected)}</td>
        <td class="num hide-narrow"${c.desync
          ? ' title="submitted against a job the pool had already replaced. Work was reissued and nothing was held against the miner."'
          : ""}>${esc(c.desync === undefined ? "" : c.desync)}</td>
        <td class="num">${blocksFound(c, algorithm)}</td>
        <td class="num">${bestShare(c, algorithm)}</td>
        <td class="num">${estimated(c)}</td>
        <td class="num">${timeToBlock(c, algorithm)}</td>
        <td class="num hide-narrow">${shareRate(c)}</td>
        <td class="num hide-narrow">${dur(c.connected_seconds || 0)}</td>
      </tr>`).join("")
    : `<tr><td colspan="14" class="note">${query ? "No matching miners." : "No miners connected."}</td></tr>`;
  view.count.textContent = channels.length
    ? `${start + 1}-${start + visible.length} of ${channels.length}`
    : "0 miners";
  view.pageLabel.textContent = `Page ${view.page + 1} of ${pages}`;
  view.previous.disabled = view.page === 0;
  view.next.disabled = view.page >= pages - 1;
}

function createAlgorithmView(algorithm) {
  const element = document.createElement("div");
  element.className = "algorithm";
  element.innerHTML = `
    <h3>${esc(algorithm.algorithm)}, <span class="algorithm-status"></span> <span class="note algorithm-tip"></span></h3>
    <div class="table-controls">
      <label>Worker <input type="search" placeholder="Search workers" aria-label="Search ${esc(algorithm.algorithm)} workers"></label>
      <label>Rows per page <select aria-label="${esc(algorithm.algorithm)} rows per page"><option value="10">10</option><option value="25">25</option></select></label>
    </div>
    <div class="table-wrap" role="region" aria-label="${esc(algorithm.algorithm)} miners" tabindex="0">
      <table>
        <thead><tr>
          <th class="num">ch</th><th>worker</th>
          <th title="The start of the address this channel's blocks pay, or of the extended key they are derived from when the miner asked for a fresh address per block. Hover a per-block row for the address its next block pays.">pays</th>
          <th class="hide-narrow">channel</th>
          <th class="hide-narrow" title="The build the miner declared when it connected, which the pool cannot check. Blank is a miner that did not say.">miner</th>
          <th class="num">shares</th><th class="num">rejected</th>
          <th class="num hide-narrow">stale</th>
          <th class="num" title="Blocks found on this connection, which starts again at zero each time the miner reconnects. Hover a figure for the worker's total across every time it has connected.">blocks</th>
          <th class="num" title="The best share this channel has produced, as a share of what a block costs at the network's current target.">best</th>
          <th class="num">estimated</th>
          <th class="num" title="How long a block should take this channel at the rate the pool has measured. An average, not a countdown.">ttf</th>
          <th class="num hide-narrow" title="Shares a minute as they have arrived. Hover a figure for the cadence the pool sized the target for.">per min</th>
          <th class="num hide-narrow">up</th>
        </tr></thead>
        <tbody></tbody>
      </table>
    </div>
    <nav class="pagination" aria-label="${esc(algorithm.algorithm)} miner pages">
      <span class="page-count"></span><span class="page-label"></span>
      <button type="button" class="previous" aria-label="Previous page" title="Previous page">&larr;</button>
      <button type="button" class="next" aria-label="Next page" title="Next page">&rarr;</button>
    </nav>`;
  const view = {
    element, data: algorithm, page: 0,
    search: element.querySelector('input'), pageSize: element.querySelector('select'),
    status: element.querySelector('.algorithm-status'), tip: element.querySelector('.algorithm-tip'),
    body: element.querySelector('tbody'), count: element.querySelector('.page-count'),
    pageLabel: element.querySelector('.page-label'), previous: element.querySelector('.previous'),
    next: element.querySelector('.next'),
  };
  view.search.addEventListener('input', () => { view.page = 0; renderAlgorithm(view); });
  view.pageSize.addEventListener('change', () => { view.page = 0; renderAlgorithm(view); });
  view.previous.addEventListener('click', () => { view.page--; renderAlgorithm(view); });
  view.next.addEventListener('click', () => { view.page++; renderAlgorithm(view); });
  return view;
}

function updateAlgorithms(algorithms) {
  panelFilled("panel-activity", algorithms.length > 0);
  const names = new Set(algorithms.map((algorithm) => algorithm.algorithm));
  for (const [name, view] of algorithmViews) {
    if (!names.has(name)) {
      view.element.remove();
      algorithmViews.delete(name);
    }
  }
  const empty = algoContainer.querySelector('.no-algorithms');
  if (empty) empty.remove();
  if (!algorithms.length) {
    algoContainer.innerHTML = '<p class="note no-algorithms">The pool is serving no algorithms.</p>';
    return;
  }
  for (const algorithm of algorithms) {
    let view = algorithmViews.get(algorithm.algorithm);
    if (!view) {
      view = createAlgorithmView(algorithm);
      algorithmViews.set(algorithm.algorithm, view);
      algoContainer.appendChild(view.element);
    }
    view.data = algorithm;
    renderAlgorithm(view);
  }
}

/* What became of the blocks the pool submitted.
 *
 * From api/blocks, which is this service's own stored table and not the
 * resolver's live answer: one writer, and the stored row is the one that has
 * been through the rules about what may overwrite what. On its own timer and
 * a slow one, because a block is found every few minutes at best and its
 * verdict changes about once.
 */
const VERDICT = {
  // Short, because this column is next to a hash on a phone. The longer
  // version of each is in the limits list at the foot of the page.
  onchain: ["ok", "in the chain"],
  lost: ["bad", "lost its race"],
  unseen: ["bad", "not at the node"],
  pending: ["note", "waiting"],
  unknown: ["note", "node not answering"],
};

/* The table is built once and only its body is replaced afterwards.
 *
 * It is on a timer, and rebuilding the whole thing every tick would throw
 * away the page the operator had turned to and the rows-per-page they chose,
 * which is the same reason the per-algorithm tables above are built this way.
 */
let blocksView = null;

/* Confetti and a banner for a block this browser has not seen yet, from
 * celebrate.js. Only a block in the chain is news: one that lost its race or
 * never reached the node is not worth a party. The colours are the page's own
 * network's, as the brand rules ask. */
const party = window.blockParty && window.blockParty({
  key: "avian-sv2-pool-seen-block",
  colors: document.documentElement.dataset.network === "mainnet"
    ? ["#34f5c6", "#34e2d5", "#17a7b6", "#19827a", "#e8b339"]
    : ["#4449cd", "#3a33bd", "#9887ef", "#3c2c88", "#e8b339"],
  describe: (found) => found.length === 1
    ? `Block ${Number(found[0].height).toLocaleString("en-US")} found`
      + (found[0].worker ? ` by ${found[0].worker}` : "")
      + (found[0].algorithm ? ` with ${found[0].algorithm}` : "")
    : `${found.length} new blocks found, the latest at height ${Number(found[0].height).toLocaleString("en-US")}`,
});

/* Paging, the filter and the page size are asked of the service, which pages
 * through every block it keeps rather than the newest few. The filter starts
 * on blocks in the chain (or still waiting for a verdict); the choice and the
 * page size are remembered in this browser. */
const BLOCK_SIZES = [10, 25, 50];
const BLOCK_SHOWS = ["chain", "off", "all"];
const blockState = { page: 1, pages: 1, size: 10, show: "chain" };
try {
  blockState.size = Number(localStorage.getItem("avian-sv2-pool-blocks-size")) || 10;
  blockState.show = localStorage.getItem("avian-sv2-pool-blocks-show") || "chain";
} catch { /* no storage: the defaults */ }
if (!BLOCK_SIZES.includes(blockState.size)) blockState.size = 10;
if (!BLOCK_SHOWS.includes(blockState.show)) blockState.show = "chain";

function remember(key, value) {
  try { localStorage.setItem(key, String(value)); } catch { /* this visit only */ }
}

function createBlocksView(container) {
  container.innerHTML = `
    <div class="table-controls">
      <div class="block-show" role="group" aria-label="Which blocks to show">
        <button type="button" data-show="chain" title="In the chain, or still waiting for the node's verdict">In the chain<span></span></button><button type="button" data-show="off" title="Lost its race to another block at the same height, or never reached the node">Off the chain<span></span></button><button type="button" data-show="all">All<span></span></button>
      </div>
      <label>Rows per page <select aria-label="Blocks found rows per page">
        <option value="10">10</option><option value="25">25</option>
        <option value="50">50</option></select></label>
    </div>
    <div class="table-wrap" role="region" aria-label="Blocks found" tabindex="0">
      <table>
        <thead><tr>
          <th>found</th><th>worker</th><th class="hide-narrow">paid</th>
          <th>algorithm</th><th class="num">height</th>
          <th>verdict</th><th class="hide-narrow">hash</th>
        </tr></thead>
        <tbody></tbody>
      </table>
    </div>
    <nav class="pagination" aria-label="Blocks found pages">
      <span class="page-count" aria-live="polite"></span><span class="page-label"></span>
      <button type="button" class="newest" aria-label="Newest blocks" title="Newest blocks">&laquo;</button>
      <button type="button" class="previous" aria-label="Newer blocks" title="Newer blocks">&larr;</button>
      <button type="button" class="next" aria-label="Older blocks" title="Older blocks">&rarr;</button>
      <button type="button" class="oldest" aria-label="Oldest blocks" title="Oldest blocks">&raquo;</button>
    </nav>
    <p class="note blocks-kept"></p>
    <p class="note">What the pool found, read back out of the chain: every
      block it makes carries the pool's tag in its coinbase, so this is the
      record and not a sample of it. A block that was submitted and never
      reached the chain has no coinbase to find, and arrives the other way,
      from the list the pool is still waiting on. Newest first, and kept on
      this service's volume, so it outlives a restart of the pool.</p>
    <p class="note">The worker is the label after the dot in the miner's
      own address, and the pool is the only thing that can say it: a
      coinbase carries the address it paid and no worker label at all. So
      the two columns come from two places, and a block found before this
      service kept either of them says so rather than saying nobody. The
      address is a prefix, which is enough to recognise your own and not
      enough to publish where everyone is paid.</p>`;
  const view = {
    shows: container.querySelectorAll('.block-show button'),
    pageSize: container.querySelector('select'),
    kept: container.querySelector('.blocks-kept'),
    body: container.querySelector('tbody'),
    count: container.querySelector('.page-count'),
    pageLabel: container.querySelector('.page-label'),
    nav: container.querySelector('.pagination'),
    newest: container.querySelector('.newest'),
    previous: container.querySelector('.previous'),
    next: container.querySelector('.next'),
    oldest: container.querySelector('.oldest'),
  };
  view.pageSize.value = String(blockState.size);
  view.pageSize.addEventListener('change', () => {
    // Keep the first row shown in view on the new page size
    const firstRow = (blockState.page - 1) * blockState.size;
    blockState.size = Number(view.pageSize.value);
    remember("avian-sv2-pool-blocks-size", blockState.size);
    blockState.page = Math.floor(firstRow / blockState.size) + 1;
    blocksTick();
  });
  view.shows.forEach((b) => b.addEventListener('click', () => {
    blockState.show = b.dataset.show;
    remember("avian-sv2-pool-blocks-show", blockState.show);
    blockState.page = 1;
    drawShow(view, null);
    blocksTick();
  }));
  const go = (page) => {
    blockState.page = Math.max(1, Math.min(page, blockState.pages));
    blocksTick();
  };
  view.newest.addEventListener('click', () => go(1));
  view.previous.addEventListener('click', () => go(blockState.page - 1));
  view.next.addEventListener('click', () => go(blockState.page + 1));
  view.oldest.addEventListener('click', () => go(blockState.pages));
  drawShow(view, null);
  return view;
}

function drawShow(view, counts) {
  view.shows.forEach((b) => {
    b.setAttribute('aria-pressed', String(b.dataset.show === blockState.show));
    const n = counts ? counts[b.dataset.show] : null;
    b.querySelector('span').textContent = n == null ? "" : ` ${Number(n).toLocaleString("en-US")}`;
  });
}

const BLOCKS_EMPTY = {
  chain: "None of the blocks found is in the chain.",
  off: "Every block found is in the chain.",
  all: "",
};

function drawBlocks(view, body) {
  const rows = body.blocks || [];
  const maturity = body.maturity || 0;
  const tipHeight = body.tip_height || 0;
  const now = Date.now() / 1000;
  drawShow(view, body.counts);
  view.kept.textContent = body.retention_days > 0
    ? `Blocks are kept for ${body.retention_days} days.` : "";
  view.body.innerHTML = rows.length ? rows.map((b) => {
    const [state, said] = VERDICT[b.verdict] || VERDICT.unknown;
    // Depth against maturity, not against six: a coinbase cannot be spent
    // until it is 100 deep on Avian, so "6 deep" would be a number borrowed
    // from another chain's habits about ordinary payments. Worked out from
    // the tip where that is known, because a row stops being asked about
    // once it settles and its stored confirmations stop with it.
    let deep = "";
    if (b.verdict === "onchain") {
      const depth = tipHeight && b.height
        ? tipHeight - b.height + 1 : b.confirmations;
      if (depth > 0) {
        deep = maturity && depth < maturity
          ? ` <span class="note">${esc(depth)} of ${esc(maturity)} to maturity</span>`
          : ` <span class="note">${maturity ? "mature, " : ""}${esc(depth)} deep</span>`;
      }
    }
    // Null is "nothing recorded this", which is not "nobody": a block
    // found before the pool could say, or one whose attribution aged out of
    // every cache before it was written down, has no answer rather than an
    // empty one, and a blank cell would read as the second.
    const nobody = '<span class="note">unknown</span>';
    const fresh = party && party.isNew(b.hash) ? ' <span class="new-badge">new</span>' : "";
    return `<tr>
      <td>${dur(Math.max(0, Math.round(now - b.first_seen)))} ago${fresh}</td>
      <td>${b.worker ? esc(b.worker) : nobody}</td>
      <td class="hide-narrow">${b.payout
        ? `<code>${esc(b.payout)}&hellip;</code>` : nobody}</td>
      <td>${esc(b.algorithm || "")}</td>
      <td class="num">${b.height === null
        ? '<span class="note">unknown</span>'
        : explored("block", b.height, esc(b.height))}</td>
      <td><span class="${state}">${said}</span>${deep}</td>
      <td class="hide-narrow"><code title="${esc(b.hash)}">${esc(b.hash.slice(0, 16))}&hellip;</code></td>
    </tr>`;
  }).join("") : `<tr><td colspan="7" class="note">${esc(BLOCKS_EMPTY[blockState.show])}</td></tr>`;
  const { page, pages, total, size } = body;
  const start = (page - 1) * size;
  view.nav.hidden = pages <= 1;
  view.count.textContent = total
    ? `${(start + 1).toLocaleString("en-US")}-${(start + rows.length).toLocaleString("en-US")} of ${total.toLocaleString("en-US")}`
    : "";
  view.pageLabel.textContent = `Page ${page} of ${pages}`;
  view.newest.disabled = view.previous.disabled = page <= 1;
  view.oldest.disabled = view.next.disabled = page >= pages;
}

function renderBlocks(body) {
  const container = document.getElementById("blocks");
  if (!container) return;
  const any = body.counts && body.counts.all > 0;
  panelFilled("panel-blocks", any);
  if (party) party.check((body.newest || []).filter((b) => b.hash));
  if (!any) {
    blocksView = null;
    container.innerHTML = `<p class="note">No block has been found yet, and
      none was submitted and lost. The chain is walked for the pool's own
      coinbase tag, so a block that connects appears here within a few
      seconds of being found.</p>`;
    return;
  }
  if (!blocksView) blocksView = createBlocksView(container);
  // The service clamps the page, since a page that existed a moment ago can
  // stop existing when a filter's count falls
  blockState.page = body.page;
  blockState.pages = body.pages;
  drawBlocks(blocksView, body);
}

async function blocksTick() {
  const { page, size, show } = blockState;
  try {
    const res = await fetch(`api/blocks?page=${page}&size=${size}&show=${show}`,
                            { cache: "no-store" });
    if (!res.ok) throw new Error("the service returned " + res.status);
    const body = await res.json();
    // Changed while this was loading: the newer request draws instead
    if (page !== blockState.page || size !== blockState.size || show !== blockState.show) return;
    renderBlocks(body);
  } catch (e) {
    // The table that is already there is better than an error in its place:
    // these rows change about once a block.
  }
}

/* The charts.
 *
 * uPlot, vendored at web/assets/uplot.js and served from this container like
 * everything else the page loads: the Content-Security-Policy is
 * script-src 'self', so a CDN would mean naming an origin that may run code
 * here. Fifty kilobytes buys a crosshair that reads every series at once,
 * drag to zoom, and a legend that hides a line on a click, none of which is
 * worth hand-drawing twice.
 *
 * Three things about the data decide how it has to be fed in.
 *
 * A missing bucket is a gap in the record and not a value of zero. The
 * sampler writes no row when the pool cannot be read, because a gap in a
 * chart is true and a zero is not. uPlot breaks a line at a null, so
 * alignSeries() puts one x position in the middle of any stretch longer than
 * a bucket and a half with nothing in it for anybody.
 *
 * A rate is delta over span, never delta alone. Each point carries the
 * seconds its differences actually cover, which is not the nominal interval
 * after an outage or across a pool restart, and dividing by the interval
 * instead would draw a collapse that never happened.
 *
 * And uPlot draws on a canvas, so it needs colours and not custom
 * properties. colour() resolves one through a probe element, which is also
 * what makes light-dark() in app.css come out as an actual colour. A theme
 * change therefore has to redraw; applyTheme() calls renderCharts().
 */

const CHART_H = 260;
/* Two series at most, told apart by dash as well as by colour. The testnet
   palette's five tones are all the same blue, so a second identity colour
   would not be a distinction at all, and colour alone is not a distinction
   everybody can see. The first takes the accent and the second a neutral,
   which also keeps the two network identities from ever being mixed. */
/* How the algorithms are told apart on a chart, in the order they sort.
 *
 * Solid, both of them. The second was dashed back when it was a neutral
 * grey and the dash was carrying the distinction; now that it has a colour
 * of its own the dash only breaks the line into specks, and a rate that
 * moves sample to sample is hard enough to follow drawn whole. The axis
 * each line belongs to is drawn in its colour and labelled with its name,
 * which is the distinction that survives a greyscale print.
 */
const SERIES_STYLE = [
  { token: "--accent", dash: [] },
  { token: "--series-2", dash: [] },
];
/* What a mark under the chart means: a block was found there, and whether
 * the chain took it.
 *
 * Two states and not five. The rug is drawn from the per-bucket counts,
 * which cover the whole window, while the verdicts come from the table,
 * which holds only the newest fifty: past that the page knows a block was
 * found and not what became of it. Colouring that difference painted the
 * older half of a day grey and read as two kinds of block, when the only
 * difference was which of them the table still had room for. So the mark
 * says found, and turns red for the one verdict worth interrupting a
 * reader over. The table below is where a block's own verdict lives.
 */
const MARK_COLOUR = { found: "--ok", lost: "--bad" };
const MARK_LABEL = { found: "block found", lost: "block lost" };
const MARK_LOST = ["lost", "unseen"];

let historyHours = 24;
// The last payload, kept so that a resize or a theme change can redraw
// without another fetch.
let historySeen = null;
// The live plots, by key, with the series they were built for. A plot is
// rebuilt when that set changes and fed new data when it has not, because
// rebuilding throws away a zoom the reader chose.
const plots = new Map();
let chartShell = null;

/* Custom properties resolved to colours.
 *
 * getPropertyValue on --ink-soft returns the literal light-dark(...) it was
 * declared as, which means nothing to a canvas. Setting it on an element and
 * reading back the computed colour is what resolves it, theme and all.
 */
const colourProbe = document.createElement("span");
colourProbe.hidden = true;
document.body.appendChild(colourProbe);

function colour(token, fallback) {
  try {
    colourProbe.style.color = "";
    colourProbe.style.color = "var(" + token + ")";
    return getComputedStyle(colourProbe).color || fallback;
  } catch (error) {
    return fallback;
  }
}

const niceMax = (v) => {
  if (!(v > 0)) return 1;
  const power = Math.pow(10, Math.floor(Math.log10(v)));
  for (const step of [1, 2, 2.5, 5]) {
    if (v <= step * power) return step * power;
  }
  return 10 * power;
};

/* An axis in one unit, chosen once from the largest value on it.
 *
 * fmt() picks a unit per value, which is right in a table and wrong on an
 * axis: ticks reading 500 H/s, 5.00 kH/s and 10.00 kH/s are three scales on
 * one line. So the unit is settled here, named in the heading, and every
 * tick is a bare number at that scale. */
const HASH_UNITS = ["H/s", "kH/s", "MH/s", "GH/s", "TH/s"];

function axisScale(max, units) {
  let index = 0, scale = 1;
  while (units && max / scale >= 1000 && index < units.length - 1) {
    scale *= 1000;
    index += 1;
  }
  const places = Number.isInteger(max / scale / 2) ? 0 : 1;
  return { unit: units ? units[index] : "", scale, places };
}

/* How long a share rate is averaged over, in seconds.
 *
 * A bucket holds whole shares, so a fifteen second one can only ever draw 0,
 * 4, 8 or 12 per minute and the line spends its time jumping between them.
 * That is the sampling resolution and not the miner: at four and a half
 * shares a minute, two buckets in five hold no share at all, which is what a
 * random search looks like when you cut it into fifteen second pieces.
 *
 * Two minutes, because the point is to show the cadence rather than to
 * flatter it. A miner that stops is still visibly at zero inside two
 * minutes, which a longer mean would blur past the point of being useful on
 * a page somebody watches to see whether their rig is working.
 *
 * A window longer than this is already aggregated into buckets of its own,
 * and ratePoints() then returns each bucket's own rate unchanged: there is
 * no quantisation left to undo once a point covers several minutes.
 */
const RATE_WINDOW = 120;
/* And for the hashrate, which needs a longer one.
 *
 * A share is found at random, so a count of them over a short stretch is
 * mostly noise: a channel aimed at six a minute has about one and a half in
 * a fifteen second bucket, and the rate drawn from that is out by most of
 * itself. The error falls as one over the root of the count, so ten minutes
 * at that cadence is sixty shares and about a seventh, which is a line
 * whose shape means something. Shorter would be honest and unreadable;
 * much longer would start hiding the thing the chart is for.
 */
const HASH_WINDOW = 600;

/* A trailing mean of a counter, as a rate per minute.
 *
 * Shares over seconds, never a mean of the rates: each point carries the
 * span its own difference covers, which is not the nominal interval after an
 * outage or across a pool restart, and averaging the rates would weigh a
 * four second point the same as a fifteen second one.
 *
 * The walk back stops at a gap, so a stretch the pool could not be read is
 * not quietly averaged across. What is on either side of it is two separate
 * things and the chart says so.
 */
function ratePoints(rows, field, gap) {
  const points = rows.map((p) => ({
    ts: p.ts,
    count: p[field] || 0,
    span: Math.max(1, p.span || 1),
  }));
  return points.map((point, i) => {
    let count = 0, seconds = 0;
    for (let j = i; j >= 0; j--) {
      if (j < i && points[j + 1].ts - points[j].ts > gap) break;
      if (point.ts - points[j].ts > RATE_WINDOW) break;
      count += points[j].count;
      seconds += points[j].span;
      if (seconds >= RATE_WINDOW) break;
    }
    return { ts: point.ts, value: seconds > 0 ? 60 * count / seconds : 0 };
  });
}

/* A trailing mean of a rate the sampler already worked out.
 *
 * Weighted by each point's own span and never a mean of the rates, for the
 * reason ratePoints gives: a four second point and a fifteen second one are
 * not equal evidence. Multiplying each rate back out by its span recovers
 * the work it stood for, and the sum of the work over the sum of the time
 * is the rate across the lot.
 *
 * The walk back stops at a gap, the same way, so two sides of an outage are
 * not averaged into each other.
 */
function smoothRate(rows, gap, window) {
  const points = rows.map((p) => ({
    ts: p.ts,
    value: Number(p.hashrate) || 0,
    span: Math.max(1, p.span || 1),
  }));
  return points.map((point, i) => {
    let work = 0, seconds = 0;
    for (let j = i; j >= 0; j--) {
      if (j < i && points[j + 1].ts - points[j].ts > gap) break;
      if (point.ts - points[j].ts > window) break;
      work += points[j].value * points[j].span;
      seconds += points[j].span;
      if (seconds >= window) break;
    }
    return { ts: point.ts, value: seconds > 0 ? work / seconds : 0 };
  });
}

/* How long a trailing mean actually covers, for the heading to say.
 *
 * Whole buckets, because that is what the walk back takes, so the span is
 * the next bucket boundary at or past the window. At a long enough window
 * the sampler's own buckets are already wider and a point is its own
 * bucket, not a mean of several.
 */
function meanSpan(perPoint, window) {
  return perPoint >= window ? perPoint
    : Math.ceil(window / perPoint) * perPoint;
}

function meanLabel(seconds) {
  return seconds % 60 === 0 ? `${seconds / 60} minute mean`
    : `${dur(seconds)} mean`;
}

/* One x array and one y array per series, which is the shape uPlot takes.
 *
 * Every timestamp any series has becomes an x position, and a series with
 * nothing at that position gets a null, which is both true and what breaks
 * the line. A stretch longer than `gap` gets an x of its own in the middle
 * with nulls all the way across, so a period nobody sampled reads as the
 * hole it is rather than as a straight line drawn over it.
 */
function alignSeries(list, gap) {
  const stamps = [...new Set(list.flatMap((s) => s.points.map((p) => p.ts)))]
    .sort((a, b) => a - b);
  const xs = [];
  for (let i = 0; i < stamps.length; i++) {
    if (i && stamps[i] - stamps[i - 1] > gap) {
      xs.push(Math.round((stamps[i] + stamps[i - 1]) / 2));
    }
    xs.push(stamps[i]);
  }
  const ys = list.map((s) => {
    const byStamp = new Map(s.points.map((p) => [p.ts, p.value]));
    return xs.map((ts) => (byStamp.has(ts) ? byStamp.get(ts) : null));
  });
  return [xs, ...ys];
}

/* The blocks, as a rug along the bottom of the hashrate chart.
 *
 * A series of its own would be a chart that is almost entirely empty: there
 * are a few blocks an hour here at best, and on a real chain a few a week.
 */
function blockRug(held, readout) {
  /* Every tick the same height.
   *
   * It used to scale with how many blocks the bucket held, which encoded
   * the count without making it readable. The ramp was a square root
   * against the busiest bucket in the window, so there was no scale to
   * read it off and the same two blocks drew a different height at six
   * hours than at a week. A reader could see that one mark was taller and
   * could not tell whether that meant two or ten, which is an encoding
   * that spends ink and settles nothing.
   *
   * So the rug answers when, which is what a rug is for, and the count
   * goes somewhere a number can be read: beside the legend, for whichever
   * bucket the cursor is on.
   */
  const marks = () => held.marks || [];
  const countAt = (ts) => marks()
    .filter((m) => m.ts === ts)
    .reduce((sum, m) => sum + (m.count || 0), 0);
  return {
    hooks: {
      setCursor: [(u) => {
        if (!readout) return;
        // The cursor snaps to the nearest x, which is the bucket, so this
        // is the bucket under the pointer and not whatever tick happens to
        // be within a pixel or two of it.
        const idx = u.cursor.idx;
        const found = idx == null ? 0 : countAt(u.data[0][idx]);
        readout.textContent = found
          ? `${found} block${found === 1 ? "" : "s"} here` : "";
      }],
      draw: (u) => {
        // Read out of the holder on every draw rather than captured once.
        // A plot that is still the right shape is fed new data instead of
        // being rebuilt, and a rug closed over the marks it was born with
        // would then be the one part of the chart that never refreshed.
        const bottom = u.bbox.top + u.bbox.height;
        const tick = 10 * devicePixelRatio;
        u.ctx.save();
        u.ctx.lineWidth = 2 * devicePixelRatio;
        for (const mark of marks()) {
          const x = u.valToPos(mark.ts, "x", true);
          if (x < u.bbox.left || x > u.bbox.left + u.bbox.width) continue;
          u.ctx.strokeStyle = mark.colour;
          u.ctx.beginPath();
          u.ctx.moveTo(x, bottom);
          u.ctx.lineTo(x, bottom - tick);
          u.ctx.stroke();
        }
        u.ctx.restore();
      },
    },
  };
}

function plotOptions(spec) {
  const ink = colour("--ink-soft", "#888");
  const line = colour("--line", "#444");
  const font = "12px " + getComputedStyle(document.body).fontFamily;
  /* One y axis, or one per series when the caller gives their units.
   *
   * spec.axes is parallel to spec.series: each entry formats its own ticks
   * and its own legend reading, so two series whose numbers are a thousand
   * apart can share a time base without either being flattened.
   */
  const sides = spec.axes
    || [{ format: spec.format, read: spec.read, unit: spec.unit }];
  const key = (i) => (spec.axes ? "y" + i : "y");
  return {
    width: spec.width,
    height: CHART_H,
    // Drag across to zoom, double click to come back. Only in x: the y axis
    // starts at zero and a rate chart that does not is a lie by framing.
    cursor: { drag: { x: true, y: false }, focus: { prox: 24 } },
    legend: { live: true },
    scales: Object.fromEntries([
      ["x", { time: true }],
      // A zero floor on every one of them. A rate chart that starts
      // somewhere else is a lie by framing, and that does not stop being
      // true because there are two of them.
      ...sides.map((a, i) => [key(i), { range: (u, min, max) => [0, niceMax(max)] }]),
    ]),
    axes: [
      { stroke: ink, font: font, grid: { show: false },
        ticks: { stroke: line, width: 1 } },
      ...sides.map((a, i) => ({
        scale: key(i),
        // Left, then right, then stacking outwards if a chain ever serves
        // more than two algorithms.
        side: i % 2 === 0 ? 3 : 1,
        // The axis is the colour of the line that belongs to it, which is
        // the only thing making a reader's eye land on the right side.
        stroke: a.token ? colour(a.token, ink) : ink,
        font: font,
        size: 52,
        label: a.label ? `${a.label} ${a.unit}` : undefined,
        labelFont: font,
        labelSize: a.label ? 18 : 0,
        // One grid, from the first axis. Two sets of horizontal lines at
        // different intervals is a plaid, not a chart.
        grid: i === 0 ? { stroke: line, width: 1 } : { show: false },
        ticks: { show: false },
        values: (u, vals) => vals.map(a.format),
      })),
    ],
    series: [
      { value: (u, ts) => (ts == null || u.cursor.idx == null ? ""
          : new Date(ts * 1000)
              .toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })) },
      ...spec.series.map((s, i) => ({
        label: s.label,
        scale: key(i),
        stroke: colour(s.token, "#888"),
        width: 2,
        dash: s.dash,
        // A null is a hole and not a zero, so nothing is drawn across it.
        spanGaps: false,
        points: { show: false },
        // Blank when the cursor is away from the chart, because the
        // legend is then a list of names and not a reading. A null while
        // the cursor is on it is a stretch nobody sampled, which is a
        // different thing and says so.
        value: (u, v) => (u.cursor.idx == null ? ""
                          : v == null ? "no sample"
                          : (sides[i] || sides[0]).read(v)),
      })),
    ],
    plugins: spec.plugins || [],
    hooks: {
      // Whether the reader has zoomed in. A new sample arrives every thirty
      // seconds and rescaling to it would undo a zoom on every tick, so the
      // refresh below only rescales while the whole range is in view.
      setScale: [(u, key) => {
        if (key !== "x") return;
        const xs = u.data[0];
        if (!xs || !xs.length) return;
        u.wholeRange = (u.scales.x.min <= xs[0]
                        && u.scales.x.max >= xs[xs.length - 1]);
      }],
    },
  };
}

function drawPlot(key, mount, series, spec) {
  if (!series.length || !series.some((s) => s.points.length)) {
    const held = plots.get(key);
    if (held) { held.plot.destroy(); plots.delete(key); }
    mount.innerHTML = "";
    return;
  }
  const data = alignSeries(series, spec.gap);
  const signature = series.map((s) => s.label).join("|") + "|" + spec.unit;
  const held = plots.get(key);
  if (held && held.signature === signature) {
    if (held.width !== spec.width) {
      held.plot.setSize({ width: spec.width, height: CHART_H });
      held.width = spec.width;
    }
    // The marks go through the holder the plugin reads, so a block found
    // since the last tick appears without the plot being rebuilt.
    held.rug.marks = spec.rug || [];
    held.plot.setData(data, held.plot.wholeRange !== false);
    return;
  }
  if (held) held.plot.destroy();
  mount.innerHTML = "";
  const rug = { marks: spec.rug || [] };
  const plugins = spec.rug ? [blockRug(rug, spec.rugReadout)] : [];
  const plot = new uPlot(plotOptions({ ...spec, series, plugins }), data,
                         mount);
  plots.set(key, { plot, signature, width: spec.width, rug });
}

/* One hashrate chart, with an axis per algorithm, and one shares chart.
 *
 * The algorithms are not on the same scale and never will be: x16rt runs in
 * megahashes and minotaurx, which is memory hard, in kilohashes. On a
 * single axis the slower one is a flat line along the bottom whatever it is
 * doing, which is the one thing a chart must not do, so each gets an axis
 * of its own in the unit its own numbers call for.
 *
 * The cost is real and worth stating. Two axes make the crossing of two
 * lines look like an event when it is an artefact of the scaling, and there
 * is nothing being compared: the algorithms have their own difficulties, so
 * one sitting above the other says nothing about either. What makes it
 * readable is that each axis is drawn in the colour of its own line and
 * says which algorithm and unit it carries, and the heading repeats which
 * side is which. Read each line against its own side and the chart is
 * honest; read the gap between them and it is not.
 *
 * Against that, one chart puts both algorithms on one time base, so a dip
 * in both at once is visibly one event rather than two charts a reader has
 * to line up by eye, and the block rug underneath is the pool's whole
 * output rather than a per-algorithm slice of it.
 *
 * Shares per minute stays one chart for the older reason, which is that
 * there the comparison is real. Both algorithms aim every channel at the
 * same cadence, so the lines sitting together is the system working and one
 * wandering off is the news.
 */
function chartLayout(host, names) {
  host.innerHTML = `
    <div class="chart-grid"><div class="chart-column">
    <div class="chart">
      <h3>Hashrate <button class="chart-info" type="button" aria-label="Hashrate measurement details" title="Hashrate measurement details" data-dialog="hash-info"><svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"></circle><path d="M12 11v5m0-8h.01"></path></svg></button><span class="note chart-unit"></span><span class="chart-latest hash-latest"></span></h3>
      <div class="chart-mount" data-chart="hash"></div>
    </div>` + `
    <p class="chart-legend"><span class="block-legend"></span><span
      class="note rug-count"></span></p>
    <dialog class="chart-dialog" id="hash-info" aria-labelledby="hash-info-title">
    <div class="chart-dialog-heading"><h2 id="hash-info-title">Hashrate measurement</h2><form method="dialog"><button type="submit" class="chart-dialog-close" aria-label="Close" title="Close"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"></path></svg></button></form></div>
    <p class="note">The work behind the shares accepted in each stretch,
      which is a measurement and not a reading off the hardware: shares are
      found at random, so the line is a trailing mean and still wanders
      around the truth. It is not the figure in the table below, which is
      that channel's average since it connected and so barely moves once a
      miner has been up a while. A break in a line is a stretch the pool
      could not be read, which is recorded as a gap rather than as a zero.
      The marks along the bottom are where blocks were found. They are all
      one height, because a mark can stand for more than one block and a
      taller tick would not say how many: hover a stretch and the count for
      it is printed beside the legend. Drag across any chart to zoom,
      double click to come back, and click a name in a legend to hide that
      line.</p></dialog></div>
    <div class="chart-column">
    <div class="chart">
      <h3>Shares per minute <button class="chart-info" type="button" aria-label="Shares per minute details" title="Shares per minute details" data-dialog="shares-info"><svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"></circle><path d="M12 11v5m0-8h.01"></path></svg></button><span class="note chart-mean"></span><span class="chart-latest shares-latest"></span></h3>
      <div class="chart-mount" data-chart="shares"></div>
    </div><dialog class="chart-dialog" id="shares-info" aria-labelledby="shares-info-title">
    <div class="chart-dialog-heading"><h2 id="shares-info-title">Shares per minute</h2><form method="dialog"><button type="submit" class="chart-dialog-close" aria-label="Close" title="Close"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"></path></svg></button></form></div>
    <p class="note shares-note"></p></dialog></div></div>`;
  host.querySelectorAll(".chart-info").forEach((button) => {
    button.addEventListener("click", () => {
      host.querySelector("#" + button.dataset.dialog).showModal();
    });
  });
  host.querySelectorAll(".chart-dialog").forEach((dialog) => {
    dialog.addEventListener("keydown", (event) => {
      if (event.key === "Escape") {
        event.preventDefault();
        dialog.close();
      }
    });
  });
  return {
    host,
    names: names.join("|"),
    unit: host.querySelector(".chart-unit"),
    hashLatest: host.querySelector(".hash-latest"),
    hash: host.querySelector('[data-chart="hash"]'),
    // The swatches are rebuilt whenever the set of states changes, and
    // the readout beside them is written by the plot's cursor, so they are
    // two nodes: replacing the first must not take the second with it.
    blockLegend: host.querySelector(".block-legend"),
    rugCount: host.querySelector(".rug-count"),
    sharesNote: host.querySelector(".shares-note"),
    mean: host.querySelector(".chart-mean"),
    sharesLatest: host.querySelector(".shares-latest"),
    shares: host.querySelector('[data-chart="shares"]'),
  };
}

function renderCharts() {
  const host = document.getElementById("charts");
  if (!host || !historySeen) return;
  const data = historySeen;
  const names = Object.keys(data.algorithms || {}).sort();
  const any = names.some((n) => (data.algorithms[n] || []).length);
  panelFilled("panel-history", any);
  if (!any) {
    for (const held of plots.values()) held.plot.destroy();
    plots.clear();
    chartShell = null;
    host.innerHTML = `<p class="note">Nothing recorded in this window yet. A
      sample is taken every ${esc(data.interval_seconds)} seconds, whether or
      not anyone has this page open, and the first one after a restart only
      sets the baseline.</p>`;
    return;
  }
  // Rebuilt when the set of algorithms changes as well as when the host
  // does, because each one now has a chart of its own to be given or taken
  // away.
  if (!chartShell || chartShell.host !== host
      || chartShell.names !== names.join("|")
      || !host.querySelector(".chart-mount")) {
    for (const held of plots.values()) held.plot.destroy();
    plots.clear();
    chartShell = chartLayout(host, names);
  }

  const width = (mount) => Math.max(1, mount.clientWidth || host.clientWidth || 1);
  const gap = (data.bucket_seconds || 15) * 1.5;

  const hashrate = names.map((n, i) => ({
    label: n,
    token: SERIES_STYLE[i % SERIES_STYLE.length].token,
    dash: SERIES_STYLE[i % SERIES_STYLE.length].dash,
    points: smoothRate(data.algorithms[n] || [], gap, HASH_WINDOW),
  }));
  const shares = names.map((n, i) => ({
    label: n,
    token: SERIES_STYLE[i % SERIES_STYLE.length].token,
    dash: SERIES_STYLE[i % SERIES_STYLE.length].dash,
    points: ratePoints(data.algorithms[n] || [], "accepted", gap),
  }));
  const latest = (list, format) => {
    const readings = list.map((series) => ({
      label: series.label,
      point: series.points[series.points.length - 1],
    })).filter((reading) => reading.point);
    const time = (point) => new Date(point.ts * 1000).toLocaleString([], {
      month: "short", day: "numeric", hour: "2-digit", minute: "2-digit",
    });
    if (!readings.length) return "";
    const aligned = readings.every((reading) => reading.point.ts === readings[0].point.ts);
    const values = readings.map(({ label, point }) =>
      `${label} ${format(point.value)}${aligned ? "" : ` (${time(point)})`}`
    ).join(" / ");
    return aligned ? `${values} (${time(readings[0].point)})` : values;
  };
  chartShell.hashLatest.textContent = latest(hashrate, fmt);
  chartShell.sharesLatest.textContent = latest(shares, (value) => value.toFixed(2) + "/min");

  /* Refusals, summed across the algorithms into one line each.
   *
   * Two more lines per kind would make the chart unreadable to say something
   * that is either zero or worth looking into whichever algorithm it came
   * from. Each is left off entirely until it has happened once: a line that
   * only ever sits on zero is a legend entry explaining a distinction nobody
   * needed.
   */
  const refusal = (field) => {
    const summed = new Map();
    let total = 0;
    for (const n of names) {
      for (const p of data.algorithms[n] || []) {
        total += p[field] || 0;
        const row = summed.get(p.ts)
          || { ts: p.ts, [field]: 0, span: 0 };
        row[field] += p[field] || 0;
        // The longest of the algorithms' spans at this timestamp, not their
        // sum: they are the same stretch of wall clock sampled twice, not
        // two stretches one after the other.
        row.span = Math.max(row.span, p.span || 1);
        summed.set(p.ts, row);
      }
    }
    const rows = [...summed.values()].sort((a, b) => a.ts - b.ts);
    return { total, points: ratePoints(rows, field, gap) };
  };
  const rejected = refusal("rejected");
  const stale = refusal("desync");
  if (rejected.total > 0) {
    shares.push({ label: "rejected", token: "--bad", dash: [],
                  points: rejected.points });
  }
  if (stale.total > 0) {
    shares.push({ label: "stale", token: "--bad", dash: [4, 3],
                  points: stale.points });
  }

  /* Where blocks were found, counted per bucket rather than listed.
   *
   * data.blocks is the verdict table, capped at the newest BLOCK_MAX_ROWS.
   * That cap is the right answer to "what became of my blocks" and the
   * wrong one for a rug: at a couple of hundred a day it is used up in a
   * few hours, so the chart drew a full day of hashrate above a rug that
   * stopped before breakfast, which reads as a pool that found nothing all
   * night. Every bucket already carries its own blocks count, windowed and
   * bucketed with the rest of the series, so the rug can be complete
   * without another query or another byte on the wire.
   *
   * What the mark says is that a block was found, which is true of every
   * one of them whether or not the table still lists it. The one thing
   * worth overriding that is a block the chain refused, which comes out of
   * the verdicts where there is still a row to read it from.
   */
  const slotSeconds = data.bucket_seconds || 15;
  const slotOf = (ts) => Math.floor(ts / slotSeconds) * slotSeconds;
  const lostSlots = new Set();
  for (const b of data.blocks || []) {
    if (b.first_seen < data.since) continue;
    // A bucket holding one lost block is drawn lost, however many of its
    // neighbours made it: that is the one in there somebody has to see.
    if (MARK_LOST.includes(b.verdict)) {
      lostSlots.add((b.algorithm || "") + "@" + slotOf(b.first_seen));
    }
  }
  const drawn = new Set();
  const marksFor = (label) => (data.algorithms[label] || [])
    .filter((p) => (p.blocks || 0) > 0)
    .map((p) => {
      const state = lostSlots.has(label + "@" + slotOf(p.ts))
        ? "lost" : "found";
      drawn.add(state);
      return {
        ts: p.ts,
        count: p.blocks,
        colour: colour(MARK_COLOUR[state], "#888"),
      };
    });
  const rugs = new Map(names.map((n) => [n, marksFor(n)]));
  // Found first, so the legend reads in the order a block goes through.
  const seenStates = ["found", "lost"].filter((s) => drawn.has(s));

  const peak = (list) => Math.max(
    0, ...list.flatMap((s) => s.points.map((p) => p.value)));

  // An axis per algorithm, each scaled to its own peak, which is what lets
  // kilohashes and megahashes share a chart without one of them vanishing.
  const axes = hashrate.map((series) => {
    const axis = axisScale(niceMax(peak([series])), HASH_UNITS);
    return {
      label: series.label,
      token: series.token,
      unit: axis.unit,
      format: (v) => (v / axis.scale).toFixed(axis.places),
      read: (v) => (v / axis.scale).toFixed(2) + " " + axis.unit,
    };
  });
  // Which side to read which line against, said in words as well as in
  // colour, because that is the one thing two axes make easy to get wrong.
  // The mean comes first, because it is the thing a reader has to know
  // before deciding what a wobble in the line is worth.
  const perPoint = data.bucket_seconds || 15;
  chartShell.unit.textContent =
    meanLabel(meanSpan(perPoint, HASH_WINDOW)) + ", "
    + axes.map((a, i) => `${i % 2 === 0 ? "left" : "right"} ${a.label}`
                         + ` ${a.unit}`).join(", ");
  // Every algorithm's blocks on one rug now, since there is one chart to
  // hang it under. Which algorithm found which is in the table below, and
  // on a solo pool the question the rug answers is simply when.
  const rug = names.flatMap((n) => rugs.get(n) || [])
    .sort((a, b) => a.ts - b.ts);
  drawPlot("hash", chartShell.hash, hashrate, {
    width: width(chartShell.hash), gap,
    // Part of the signature that decides on a rebuild, so a change of unit
    // or of the algorithms on offer redraws rather than relabels.
    unit: axes.map((a) => `${a.label} ${a.unit}`).join("|"),
    axes,
    rug,
    rugReadout: chartShell.rugCount,
  });
  drawPlot("shares", chartShell.shares, shares, {
    width: width(chartShell.shares), gap, unit: "per minute",
    format: (v) => (Number.isInteger(v) ? String(v) : v.toFixed(1)),
    read: (v) => v.toFixed(2) + "/min",
  });

  chartShell.blockLegend.innerHTML = seenStates.map((s) => `<span
    ><svg width="18" height="8" aria-hidden="true" focusable="false"
      ><line x1="9" y1="0" x2="9" y2="8" stroke="var(${MARK_COLOUR[s]})"
             stroke-width="2"></line></svg
    >${esc(MARK_LABEL[s])}</span>`).join("");
  // What the heading claims has to be what ratePoints() actually did, by
  // the same reckoning as the hashrate's.
  chartShell.mean.textContent = meanLabel(meanSpan(perPoint, RATE_WINDOW));
  chartShell.sharesNote.textContent =
    (rejected.total > 0
      ? "Rejected shares are summed across both algorithms. "
      : "No share has been rejected in this window. ")
    + (stale.total > 0
      ? "Stale is a share sent against a job the pool had already replaced: "
        + "refused, work reissued, and not counted against the miner. "
      : "")
    + "Each point is the mean over the time before it, because a bucket "
    + "holds whole shares and the raw count can only draw a few rates: at "
    + "this cadence two buckets in five hold no share at all, which is what "
    + "a random search looks like cut into pieces and not a miner stopping. "
    + "The cadence each miner is aimed at is set once from the hash rate it "
    + "declared, so a line that sits well off the others is a declaration "
    + "that was wrong rather than a miner that is struggling.";
}

async function historyTick() {
  try {
    const res = await fetch(
      "api/history?hours=" + encodeURIComponent(historyHours),
      { cache: "no-store" });
    if (!res.ok) throw new Error("the service returned " + res.status);
    historySeen = await res.json();
    renderCharts();
  } catch (e) {
    // The chart already drawn is better than an error in its place.
  }
}

const historyWindow = document.getElementById("history-window");
if (historyWindow) {
  historyWindow.addEventListener("change", () => {
    historyHours = Number(historyWindow.value) || 24;
    historyTick();
  });
}
// Resized rather than redrawn: the width is measured rather than scaled,
// because a canvas stretched to fit would take its text with it.
let resizeTimer = 0;
addEventListener("resize", () => {
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(renderCharts, 150);
});

async function tick() {
  let data;
  try {
    const res = await fetch("api/stats", { cache: "no-store" });
    if (!res.ok) {
      // The service says why in the body, because the reason is often not a
      // fault: while the node catches up the pool has nothing to serve and
      // is correctly absent, and a status code cannot tell that from an
      // outage. The status alone is the fallback, not the message.
      let said = null;
      try { said = await res.json(); } catch (_) { said = null; }
      showBanner((said && said.error) ||
        ("Cannot reach the pool: the page's API returned " + res.status +
         ". Displayed data may be stale."),
        Boolean(said && said.waiting));
      return;
    }
    data = await res.json();
    showBanner("", false);
  } catch (e) {
    // Not a wait, whatever the last tick decided: this is the page failing to
    // reach its own service, which is the one case the red banner is for.
    showBanner("Cannot reach the pool: " + e.message
               + ". Displayed data may be stale.", false);
    return;
  }

  let miners = 0, blocks = 0, accepted = 0, confirmed = 0;
  const rates = [];
  for (const a of data.algorithms || []) {
    blocks += a.blocks_submitted || 0;
    confirmed += a.blocks_confirmed || 0;
    let rate = 0;
    for (const c of a.channels || []) {
      miners++;
      rate += c.estimated_hashrate || 0;
      accepted += c.accepted || 0;
    }
    rates.push([a.algorithm, rate]);
  }
  // Sorted by name, like the charts, so a tile does not change places when
  // the pool happens to report its algorithms in another order.
  rates.sort(([left], [right]) => String(left).localeCompare(String(right)));

  /* A hashrate each, because the sum of them was not a quantity.
   *
   * These are the same two numbers the hashrate chart draws against two
   * axes, and for the reason written over chartLayout(): x16rt runs in
   * megahashes and minotaurx, which is memory hard, in kilohashes, so
   * adding them is adding different units of work. The old single figure
   * was the faster algorithm with the slower one lost below its last
   * decimal place, published under a label that claimed to be the pool.
   *
   * The counts beside them do still add up. A block is a block whatever
   * found it; both algorithms aim every channel at the same
   * shares-per-minute cadence, which is the same argument the shares chart
   * makes for one axis; and the uptime is the pool's rather than an
   * algorithm's.
   *
   * Nothing to estimate still prints one zero rather than dropping the
   * tile, so a pool serving no algorithms keeps the row it had.
   */
  const estimates = rates.length
    ? rates.map(([name, rate]) => [name + " estimated", fmt(rate)])
    : [["Estimated", fmt(0)]];

  /* One block figure, because the two of them were usually one number.
   *
   * These stood side by side as "Blocks in chain" and "Submitted", and on a
   * pool whose node takes every block it is handed they read 692 and 692: a
   * tile spending its width repeating its neighbour. Worse than redundant,
   * because on the rare tick where they do differ the smaller one is the
   * one labelled as the chain's, which reads as a node running behind the
   * network. That is the opposite of what the gap means: the node is fine
   * and it is the pool that has not yet been told what became of a hash.
   *
   * So the figure is the provable one, and the gap is a word in the label
   * rather than a tile of its own. It is zero almost always, it lasts a
   * tick or two when it is not, and a seventh tile appearing and going
   * again would resize every figure in the row for a second each time a
   * block was found. What the gap is, and how the node is asked to settle
   * it, is the blocks table further down and the note beneath it.
   */
  const unconfirmed = Math.max(blocks - confirmed, 0);
  const tiles = [
    ["Miners", miners],
    ["Shares", accepted],
    [unconfirmed ? "Blocks, " + unconfirmed + " unconfirmed" : "Blocks",
     confirmed],
    ...estimates,
    ["Uptime", dur(data.uptime_seconds || 0)],
  ];
  const summary = document.getElementById("summary");
  // The column count, because the row is one row: six was written into the
  // stylesheet when six was all there could be, and an algorithm is a tile
  // now. See the note on .row in app.css.
  summary.style.setProperty("--stats", String(tiles.length));
  // And how wide the widest figure is, in characters, which is what sizes
  // them: see the note on .stat b in app.css.
  summary.style.setProperty("--figure-chars",
    String(Math.max(...tiles.map(([, value]) => String(value).length))));
  summary.innerHTML = tiles.map(([k, v]) =>
    `<div class="stat"><b>${esc(v)}</b><span>${esc(k)}</span></div>`).join("");

  const key = data.authority_public_key || "";
  const keyBox = document.getElementById("authority");
  if (keyBox) {
    keyBox.innerHTML = key
      ? `<b>Verify you are talking to this pool</b><br>
         <span class="note">Use this key with
         <code>--sv2-authority</code>. Without that flag the connection
         is encrypted but authenticates nobody, so anything able to reroute
         the traffic can take your hashrate.</span><br><code>${esc(key)}</code><br>
         <span class="note">This page is served over plain HTTP, so treat the
         key here as convenience rather than proof. Check it against a source
         you already trust before relying on it.</span>`
      : "";
  }

  /* The donation card, which app.py renders and hides. Kept in step here
     so a pool reconfigured and restarted under an open page stops inviting
     an offer it can no longer pay, and starts when it can, without anybody
     reloading. A pool that does not report the field at all leaves the card
     as the server left it: absence is an older pool, not a refusal. */
  /* The same key, in the field a HiveOS sheet wants it in. Written here as
     well as server side for the reason the card above is: a pool restarted
     under an open page has a new key, and a sheet filled in from the old one
     fails its handshake with nothing on screen to say why. */
  const hivePass = document.getElementById("hive-pass");
  if (hivePass && key) hivePass.textContent = key;

  const donate = document.getElementById("donate");
  if (donate && "donations_accepted" in data) {
    donate.hidden = !data.donations_accepted;
  }

  updateAlgorithms(data.algorithms || []);
}
tick();
setInterval(tick, 5000);
blocksTick();
setInterval(blocksTick, 15000);
// Slower again: the finest bucket the sampler can produce is its own
// interval, so polling faster than this redraws the same picture.
historyTick();
setInterval(historyTick, 30000);

/* The theme control: a menu of three, not a cycle.

   theme.js has already applied any stored choice by the time this runs, so
   what is left here is the control. System is one of the three rather than
   the absence of the other two: somebody who picked dark needs a way back to
   following their machine, and a cycle makes them pass through a theme they
   did not want to get there.

   None of this changes what is stored - "light" or "dark" in localStorage,
   and nothing at all for System - so theme.js and app.css are untouched by
   the control growing a menu.

   The ARIA is a menu button: aria-haspopup and aria-expanded on the button,
   role="menu" on the panel, and role="menuitemradio" on each row because the
   three are one choice rather than three commands. Arrow keys move within
   it, Escape leaves it, and focus moving anywhere outside closes it. */
const THEME_ICON = { system: "monitor", light: "sun", dark: "moon" };
const THEME_NAME = { system: "System", light: "Light", dark: "Dark" };

const themeRoot = document.querySelector(".theme");
const themeButton = document.getElementById("theme-button");
const themeMenu = document.getElementById("theme-menu");
const themeItems = themeMenu
  ? Array.from(themeMenu.querySelectorAll("[data-choice]"))
  : [];

function currentTheme() {
  const set = document.documentElement.dataset.theme;
  return set === "light" || set === "dark" ? set : "system";
}

function showTheme() {
  const now = currentTheme();
  document.querySelector("#theme-button-icon use")
          .setAttribute("href", "#icon-" + THEME_ICON[now]);
  /* The visually-hidden span is the button's accessible name and the title
     is the tooltip for everyone else. Both exist because the button shows
     only a picture, and both have to follow the icon or they become a
     confident label for the wrong thing. */
  document.getElementById("theme-button-name").textContent = THEME_NAME[now];
  themeButton.title = "Theme: " + THEME_NAME[now];
  for (const item of themeItems) {
    item.setAttribute("aria-checked", String(item.dataset.choice === now));
  }
}

function menuIsOpen() {
  return !themeMenu.hidden;
}

function openMenu() {
  themeMenu.hidden = false;
  themeButton.setAttribute("aria-expanded", "true");
  /* Opening lands on the row already in force, so the menu starts where the
     page is rather than at the top of a list. */
  const checked = themeItems.find(
    (item) => item.getAttribute("aria-checked") === "true");
  (checked || themeItems[0]).focus();
}

function closeMenu(refocus) {
  /* Focus cannot be left inside a menu that is no longer there. Chrome moves
     it to the body on its own once the element is hidden, but that is the
     browser rescuing us rather than us being right, and the button is where
     a keyboard user expects to resume from in any case. */
  const wasInside = themeMenu.contains(document.activeElement);
  themeMenu.hidden = true;
  themeButton.setAttribute("aria-expanded", "false");
  if (refocus || wasInside) themeButton.focus();
}

function applyTheme(choice) {
  if (choice === "system") {
    delete document.documentElement.dataset.theme;
  } else {
    document.documentElement.dataset.theme = choice;
  }
  /* The charts are drawn on a canvas with colours resolved at the time, so
     unlike everything else on the page they do not follow a theme on their
     own. Everything else here is CSS and needs nothing. */
  renderCharts();
  try {
    if (choice === "system") {
      window.localStorage.removeItem("theme");
    } else {
      window.localStorage.setItem("theme", choice);
    }
  } catch (err) {
    /* Storage can be blocked. The choice still applies to this page, it just
       will not survive a reload, which is better than refusing to switch. */
  }
  showTheme();
}

if (themeRoot && themeButton && themeMenu && themeItems.length) {
  themeRoot.hidden = false;
  showTheme();

  themeButton.addEventListener("click", () => {
    if (menuIsOpen()) closeMenu(false); else openMenu();
  });

  themeButton.addEventListener("keydown", (ev) => {
    if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
      ev.preventDefault();
      openMenu();
    } else if (ev.key === "Escape" && menuIsOpen()) {
      ev.preventDefault();
      closeMenu(true);
    }
  });

  for (const item of themeItems) {
    item.addEventListener("click", () => {
      applyTheme(item.dataset.choice);
      closeMenu(true);
    });
  }

  themeMenu.addEventListener("keydown", (ev) => {
    const at = themeItems.indexOf(document.activeElement);
    if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
      ev.preventDefault();
      const step = ev.key === "ArrowDown" ? 1 : -1;
      const count = themeItems.length;
      themeItems[(at + step + count) % count].focus();
    } else if (ev.key === "Home") {
      ev.preventDefault();
      themeItems[0].focus();
    } else if (ev.key === "End") {
      ev.preventDefault();
      themeItems[themeItems.length - 1].focus();
    } else if (ev.key === "Escape") {
      ev.preventDefault();
      closeMenu(true);
    }
  });

  /* A click anywhere else closes it. The button's own click is inside
     themeRoot, so this never fights the toggle above. */
  document.addEventListener("click", (ev) => {
    if (menuIsOpen() && !themeRoot.contains(ev.target)) closeMenu(false);
  });

  /* Tabbing out closes it too. focusout rather than blur because blur does
     not bubble, and deferred because at the moment it fires the incoming
     element does not have focus yet, so contains() would say no every time
     and the menu would close while moving within itself. */
  themeRoot.addEventListener("focusout", () => {
    window.setTimeout(() => {
      if (menuIsOpen() && !themeRoot.contains(document.activeElement)) {
        closeMenu(false);
      }
    }, 0);
  });
}

/* The explanation a cell has no room for, in something better than a title.
 *
 * The markup still writes title. This moves it to data-tip the first time an
 * element is pointed at or focused, and the move is what suppresses the
 * native tooltip: there is no way to style or delay a title, only to not
 * have one. Doing it then rather than at startup buys two things. The tables
 * are rewritten on every tick, and a title arriving with new markup is
 * picked up with nothing to remember to call. And a page whose script fails
 * to load keeps the native tooltips it has always had, which is the whole of
 * the fallback.
 *
 * What this does not fix: a th or a span is not focusable, so its
 * explanation is still reachable only by pointer. That was true of the title
 * it replaces. The page already has the right pattern for the few that
 * deserve better, in the chart-info button beside each chart heading.
 */
const tip = document.createElement("div");
tip.className = "tip";
tip.id = "page-tip";
tip.setAttribute("role", "tooltip");

let tipFor = null;
let tipTimer = 0;
let tipWatch = 0;

/* The text, hoisted out of title on first contact. An element that has
   neither attribute answers with nothing, which is most of them. */
function tipText(el) {
  const held = el.getAttribute("title");
  if (held !== null) {
    el.removeAttribute("title");
    if (held.trim()) el.setAttribute("data-tip", held);
  }
  return el.getAttribute("data-tip") || "";
}

function tipTrigger(node) {
  return node && node.closest ? node.closest("[title], [data-tip]") : null;
}

/* Above the trigger when there is room, below when there is not, and never
   off either edge. */
function placeTip(el) {
  const GUTTER = 8;
  const GAP = 8;
  const at = el.getBoundingClientRect();
  const box = tip.getBoundingClientRect();
  const left = Math.max(GUTTER, Math.min(
    at.left + at.width / 2 - box.width / 2,
    window.innerWidth - GUTTER - box.width));
  const above = at.top - GAP - box.height >= GUTTER;
  tip.style.left = `${Math.round(left)}px`;
  tip.style.top = `${Math.round(above ? at.top - GAP - box.height
                                      : at.bottom + GAP)}px`;
  tip.dataset.side = above ? "above" : "below";
  tip.style.setProperty("--arrow-x", `${Math.round(Math.max(12, Math.min(
    at.left + at.width / 2 - left, box.width - 12)))}px`);
}

function showTip(el) {
  const said = tipText(el);
  if (!said) { hideTip(); return; }
  window.clearTimeout(tipTimer);
  tip.textContent = said;
  /* Above an open dialog means inside it. A modal dialog is drawn in the top
     layer, where no z-index in the body below it can reach. */
  const host = el.closest("dialog[open]") || document.body;
  if (tip.parentNode !== host) host.appendChild(tip);
  placeTip(el);
  tip.setAttribute("data-shown", "");
  /* Described by it only where that adds something. On the icon buttons the
     title repeats the aria-label word for word, and pointing at both makes a
     screen reader read the same four words twice. */
  const named = (el.getAttribute("aria-label") || el.textContent || "").trim();
  if (named !== said) el.setAttribute("aria-describedby", tip.id);
  tipFor = el;
  /* The tables are rewritten every few seconds. A tooltip whose element was
     replaced under a still pointer is describing something that is not there
     any more, and no pointer event fires to say so, because the pointer did
     not move. Rows also reorder, which moves a trigger out from under it. */
  window.clearInterval(tipWatch);
  tipWatch = window.setInterval(() => {
    if (!tipFor) return;
    if (tipFor.isConnected) placeTip(tipFor); else hideTip();
  }, 1000);
}

function hideTip() {
  window.clearTimeout(tipTimer);
  window.clearInterval(tipWatch);
  if (tipFor) tipFor.removeAttribute("aria-describedby");
  tipFor = null;
  tip.removeAttribute("data-shown");
}

document.addEventListener("pointerover", (ev) => {
  // A touch reports pointerover too, just before the tap. That case is
  // handled on pointerdown, where a second tap can dismiss it again.
  if (ev.pointerType === "touch") return;
  const el = tipTrigger(ev.target);
  if (!el) { if (tipFor) hideTip(); return; }
  if (el !== tipFor) showTip(el);
});

document.addEventListener("pointerout", (ev) => {
  if (ev.pointerType === "touch") return;
  // Moving onto a child of the same trigger is not leaving it. Leaving the
  // window gives no relatedTarget at all, which contains() reads as away.
  if (tipFor && !tipFor.contains(ev.relatedTarget)) hideTip();
});

document.addEventListener("pointerdown", (ev) => {
  if (ev.pointerType !== "touch") return;
  const el = tipTrigger(ev.target);
  if (!el || el === tipFor) { hideTip(); return; }
  showTip(el);
  // Nothing on a touch screen means "moved away", so it goes by itself.
  // Long enough to read a hundred characters, short enough not to sit over
  // the row underneath. The tap itself is not swallowed: a button that
  // carries one of these still does what it is for.
  tipTimer = window.setTimeout(hideTip, 6000);
});

document.addEventListener("focusin", (ev) => {
  const el = tipTrigger(ev.target);
  // focus-visible so that clicking a button does not leave its own label
  // hanging over the page afterwards.
  if (el && el.matches(":focus-visible")) showTip(el); else hideTip();
});

document.addEventListener("focusout", hideTip);

document.addEventListener("keydown", (ev) => {
  if (ev.key === "Escape") hideTip();
});

// Capturing, because the one that matters is the table scrolling sideways
// inside its own box rather than the window moving.
window.addEventListener("scroll", hideTip, { passive: true, capture: true });
window.addEventListener("resize", hideTip);
