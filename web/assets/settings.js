// The Settings section: loads the saved values, saves them, and waits for the
// pool to come back with them. Only served where settings are enabled.
(function () {
  'use strict';
  const form = document.getElementById('settings-form');
  if (!form) return;
  const $ = (id) => document.getElementById(id);
  const tag = $('set-tag'), spm = $('set-spm'), address = $('set-address'), fee = $('set-fee');
  const save = $('settings-save'), msg = $('settings-msg');
  let loaded = null, limits = null, prefix = '/avian-sv2/', busy = false;
  // The install id, the last part of a live tag when it is 8 hex digits
  const idOf = (live) => {
    if (!live || !live.startsWith(prefix) || !live.endsWith('/')) return '';
    const last = live.slice(prefix.length, -1).split('/').pop();
    return /^[0-9a-f]{8}$/.test(last) ? last : '';
  };
  let installId = '';
  const fullTag = (name) => prefix + name + '/' + (installId ? installId + '/' : '');
  const showId = (live) => {
    const id = idOf(live);
    if (!id) return;
    installId = id;
    $('set-tag-id').textContent = '/' + id + '/';
    tag.placeholder = 'optional name';
  };

  const say = (text, kind) => { msg.textContent = text; msg.className = 'note' + (kind ? ' ' + kind : ''); };
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const getJson = async (url) => {
    const res = await fetch(url, { cache: 'no-store' });
    if (!res.ok) throw new Error(res.status);
    return res.json();
  };

  function read() {
    return {
      coinbase_tag_name: tag.value.trim(),
      shares_per_minute: Number(spm.value),
      operator_fee_address: address.value.trim(),
      operator_fee_bp: Math.round(Number(fee.value || 0) * 100),
    };
  }

  function show(v) {
    tag.value = v.coinbase_tag_name;
    spm.value = v.shares_per_minute;
    address.value = v.operator_fee_address;
    fee.value = v.operator_fee_bp / 100;
  }

  function check(v) {
    if (/[^\x20-\x7e]|\//.test(v.coinbase_tag_name)) {
      return 'The tag name may use plain ASCII letters, digits, spaces and punctuation other than /.';
    }
    if (v.coinbase_tag_name.length > limits.tag_name) return 'The tag name is too long.';
    if (!(v.shares_per_minute >= limits.spm_min && v.shares_per_minute <= limits.spm_max)) {
      return 'Shares per minute must be between ' + limits.spm_min + ' and ' + limits.spm_max + '.';
    }
    if (!(v.operator_fee_bp >= 0 && v.operator_fee_bp <= limits.fee_bp_max)) {
      return 'The fee must be between 0 and ' + limits.fee_bp_max / 100 + '%.';
    }
    if (v.operator_fee_bp > 0 && !v.operator_fee_address) return 'A fee needs an address to pay it to.';
    return '';
  }

  function changed() {
    const v = read();
    const dirty = Object.keys(v).some((k) => String(v[k]) !== String(loaded[k]));
    save.disabled = busy || !dirty;
  }

  async function liveTag() {
    try {
      const stats = await getJson('api/stats');
      showId(stats.coinbase_tag);
      return stats;
    } catch (e) {
      return null;
    }
  }

  // Back when the pool answers with a shorter uptime than before the save
  async function waitForRestart(before, wanted) {
    for (let i = 0; i < 45; i++) {
      await sleep(2000);
      let stats;
      try { stats = await getJson('api/stats'); } catch (e) { continue; }
      if (before && stats.uptime_seconds >= before.uptime_seconds + i * 2) continue;
      const tagOk = !wanted.coinbase_tag_name || stats.coinbase_tag === fullTag(wanted.coinbase_tag_name);
      const feeOk = stats.operator_fee_bp === undefined || stats.operator_fee_bp === wanted.operator_fee_bp;
      if (tagOk && feeOk) {
        say('The pool is running with the new settings. Miners reconnect on their own.', 'ok');
      } else {
        say('The pool is running, but not with the saved settings. Its log in the Umbrel app says why.', 'bad');
      }
      showId(stats.coinbase_tag);
      return;
    }
    say('The pool has not come back yet. Check the app\'s log if this lasts.', 'bad');
  }

  form.addEventListener('input', () => { say(''); changed(); });

  $('settings-defaults').addEventListener('click', () => {
    show({ coinbase_tag_name: '', shares_per_minute: limits.spm_default, operator_fee_address: '', operator_fee_bp: 0 });
    say('');
    changed();
  });

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const v = read();
    const problem = check(v);
    if (problem) { say(problem, 'bad'); return; }
    busy = true; save.disabled = true;
    say('Saving…');
    const before = await liveTag();
    try {
      const res = await fetch('api/settings', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(v),
      });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) { say(body.error || 'Saving failed (' + res.status + ').', 'bad'); return; }
      loaded = body.values;
      show(loaded);
      say('Saved. The pool is restarting with the new settings…');
      await waitForRestart(before, loaded);
    } catch (e) {
      say('Saving failed: the page could not reach this app.', 'bad');
    } finally {
      busy = false;
      changed();
    }
  });

  (async () => {
    try {
      const info = await getJson('api/settings');
      if (!info.enabled) return;
      loaded = info.values; limits = info.limits; prefix = info.tag_prefix || prefix;
      address.placeholder = info.hrp + '1q…, or leave empty';
      spm.min = limits.spm_min; spm.max = limits.spm_max;
      fee.max = limits.fee_bp_max / 100;
      show(loaded);
      form.hidden = false;
      changed();
      liveTag();
    } catch (e) {
      say('The settings could not be loaded.', 'bad');
      form.hidden = false;
    }
  })();
})();
