/* Bauwagen OS – Bedienfeld
 *
 * Wichtig: Nur ES5! Das iPad 4 hat Safari 10 (iOS 10.3.3).
 * Also kein let/const, keine Pfeilfunktionen, keine Template-Strings,
 * kein fetch/Promise – stattdessen var, function und XMLHttpRequest.
 */
(function () {
  'use strict';

  var POLL_MS = 1500;
  var WEEKDAYS = ['Sonntag', 'Montag', 'Dienstag', 'Mittwoch', 'Donnerstag', 'Freitag', 'Samstag'];
  var MONTHS = ['Januar', 'Februar', 'März', 'April', 'Mai', 'Juni', 'Juli',
                'August', 'September', 'Oktober', 'November', 'Dezember'];

  var state = null;          // letzter Stand vom Server
  var stateAt = 0;           // wann (lokale Zeit) er ankam
  var failCount = 0;
  var playlistsLoaded = false;
  var playlistsLoading = false;
  var volDragging = false;
  var volSendTimer = null;
  var volPending = null;
  var volHoldUntil = 0;      // nach eigener Änderung kurz nicht vom Server überschreiben

  function $(id) { return document.getElementById(id); }

  // ------------------------------------------------------------------
  // Netzwerk
  // ------------------------------------------------------------------
  function request(method, url, body, done) {
    var xhr = new XMLHttpRequest();
    xhr.open(method, url, true);
    xhr.timeout = 12000;
    if (body !== undefined) {
      xhr.setRequestHeader('Content-Type', 'application/json');
    }
    xhr.onreadystatechange = function () {
      if (xhr.readyState !== 4) { return; }
      var data = null;
      try { data = JSON.parse(xhr.responseText); } catch (e) { data = null; }
      if (done) { done(xhr.status >= 200 && xhr.status < 300, data, xhr.status); }
    };
    xhr.send(body !== undefined ? JSON.stringify(body) : null);
  }

  function spotify(path, body, done) {
    request('POST', '/api/spotify/' + path, body || {}, function (ok) {
      if (!ok) { toast('Spotify hat nicht reagiert'); }
      setTimeout(poll, 250);
      if (done) { done(ok); }
    });
  }

  // ------------------------------------------------------------------
  // Hilfen
  // ------------------------------------------------------------------
  function pad(n) { return n < 10 ? '0' + n : '' + n; }

  function fmtTime(ms) {
    if (!ms || ms < 0) { ms = 0; }
    var s = Math.floor(ms / 1000);
    return Math.floor(s / 60) + ':' + pad(s % 60);
  }

  function setText(el, text) {
    if (el.textContent !== text) { el.textContent = text; }
  }

  function show(id, visible) {
    var el = $(id);
    var has = el.className.indexOf('hidden') !== -1;
    if (visible && has) {
      el.className = el.className.replace(/\s*hidden/g, '');
    } else if (!visible && !has) {
      el.className += ' hidden';
    }
  }

  function toggleClass(el, cls, on) {
    var re = new RegExp('(^|\\s)' + cls + '(\\s|$)');
    var has = re.test(el.className);
    if (on && !has) { el.className += ' ' + cls; }
    if (!on && has) { el.className = el.className.replace(re, ' ').replace(/\s+$/, ''); }
  }

  var toastTimer = null;
  function toast(msg) {
    var el = $('toast');
    el.textContent = msg;
    toggleClass(el, 'show', true);
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { toggleClass(el, 'show', false); }, 2500);
  }

  // Schnelles Antippen: auf touchend reagieren statt auf den verzögerten click.
  function onTap(el, fn) {
    var moved = false;
    var touched = false;
    el.addEventListener('touchstart', function () { moved = false; touched = true; }, false);
    el.addEventListener('touchmove', function () { moved = true; }, false);
    el.addEventListener('touchend', function (e) {
      if (!moved) { e.preventDefault(); fn(e); }
    }, false);
    el.addEventListener('click', function (e) {
      if (touched) { return; } // schon per Touch erledigt
      fn(e);
    }, false);
  }

  // ------------------------------------------------------------------
  // Uhr
  // ------------------------------------------------------------------
  function tickClock() {
    var d = new Date();
    var t = pad(d.getHours()) + ':' + pad(d.getMinutes());
    setText($('clock'), t);
    setText($('idle-clock'), t);
    setText($('idle-date'), WEEKDAYS[d.getDay()] + ', ' + d.getDate() + '. ' + MONTHS[d.getMonth()]);
  }

  // ------------------------------------------------------------------
  // Anzeige
  // ------------------------------------------------------------------
  function currentStatus() {
    return state && state.spotify && state.spotify.status;
  }

  function render() {
    var offline = !state;
    var sp = state ? state.spotify : null;
    var st = sp ? sp.status : null;
    var airplay = state && state.airplay && state.airplay.active;
    var track = st && st.track;
    var spotifyPlaying = !!(track && !st.stopped);
    var spotifyActive = spotifyPlaying && !st.paused;

    // Was gerade wirklich spielt, hat Vorrang. AirPlay-Start pausiert Spotify,
    // läuft Spotify trotzdem, wurde es danach bewusst gestartet.
    var view = 'idle';
    if (offline) { view = 'offline'; }
    else if (spotifyActive) { view = 'player'; }
    else if (airplay) { view = 'airplay'; }
    else if (sp && sp.pairing && sp.pairing.code) { view = 'pairing'; }
    else if (spotifyPlaying) { view = 'player'; }

    show('view-offline', view === 'offline');
    show('view-pairing', view === 'pairing');
    show('view-airplay', view === 'airplay');
    show('view-idle', view === 'idle');
    show('view-player', view === 'player');

    if (state) {
      setText($('name'), state.name || 'Bauwagen');
      var names = document.querySelectorAll('.devname');
      for (var i = 0; i < names.length; i++) { setText(names[i], state.name || 'Bauwagen'); }
    }

    toggleClass($('src-spotify'), 'on-spotify', !!(spotifyPlaying && !st.paused && !airplay));
    toggleClass($('src-airplay'), 'on-airplay', !!airplay);

    if (view === 'pairing') {
      setText($('pair-code'), sp.pairing.code);
    }

    if (view === 'player') { renderPlayer(st); }

    renderVolume();

    if (sp && sp.session && !playlistsLoaded && !playlistsLoading) {
      loadPlaylists();
    }
    markPlayingPlaylist();
  }

  function renderPlayer(st) {
    var tr = st.track;
    setText($('title'), tr.name || '');
    setText($('artist'), (tr.artist_names || []).join(', '));
    setText($('context'), st.context_name || '');

    var img = $('cover');
    var url = tr.album_cover_url || '';
    if (url) {
      if (img.getAttribute('src') !== url) { img.setAttribute('src', url); }
      show('cover', true);
      show('cover-empty', false);
    } else {
      show('cover', false);
      show('cover-empty', true);
    }

    setText($('btn-play'), st.paused ? '▶' : '❚❚');
    toggleClass($('btn-shuffle'), 'on', !!st.shuffle_context);
    renderProgress();
  }

  function renderProgress() {
    var st = currentStatus();
    if (!st || !st.track) { return; }
    var pos = st.track.position || 0;
    if (!st.paused && !st.buffering) {
      pos += new Date().getTime() - stateAt;
    }
    var dur = st.track.duration || 0;
    if (dur && pos > dur) { pos = dur; }
    setText($('pos'), fmtTime(pos));
    setText($('dur'), fmtTime(dur));
    $('bar-fill').style.width = (dur ? Math.round(pos / dur * 1000) / 10 : 0) + '%';
  }

  function renderVolume() {
    var v = state && state.volume;
    var slider = $('vol-slider');
    if (!v || !v.available || v.value === null || v.value === undefined) {
      setText($('vol-value'), '–');
      return;
    }
    slider.max = v.limit || 100;
    if (!volDragging && new Date().getTime() > volHoldUntil) {
      slider.value = v.value;
      setText($('vol-value'), v.value + ' %');
    }
  }

  // ------------------------------------------------------------------
  // Abfrage
  // ------------------------------------------------------------------
  function poll() {
    request('GET', '/api/state', undefined, function (ok, data) {
      if (ok && data) {
        state = data;
        stateAt = new Date().getTime();
        failCount = 0;
      } else {
        failCount++;
        if (failCount >= 3) { state = null; }
      }
      render();
    });
  }

  // ------------------------------------------------------------------
  // Lautstärke
  // ------------------------------------------------------------------
  function queueVolume(value) {
    value = Math.max(0, Math.min(parseInt($('vol-slider').max, 10) || 100, value));
    $('vol-slider').value = value;
    setText($('vol-value'), value + ' %');
    volPending = value;
    volHoldUntil = new Date().getTime() + 2500;
    if (volSendTimer) { return; }
    volSendTimer = setTimeout(sendVolume, 150);
  }

  function sendVolume() {
    var value = volPending;
    volPending = null;
    request('POST', '/api/volume', { value: value }, function () {
      volSendTimer = null;
      if (volPending !== null) { volSendTimer = setTimeout(sendVolume, 150); }
    });
  }

  function bindVolume() {
    var slider = $('vol-slider');
    slider.addEventListener('touchstart', function () { volDragging = true; }, false);
    slider.addEventListener('touchend', function () {
      volDragging = false;
      queueVolume(parseInt(slider.value, 10));
    }, false);
    slider.addEventListener('input', function () { queueVolume(parseInt(slider.value, 10)); }, false);
    slider.addEventListener('change', function () { queueVolume(parseInt(slider.value, 10)); }, false);
    onTap($('vol-down'), function () { queueVolume(parseInt(slider.value, 10) - 5); });
    onTap($('vol-up'), function () { queueVolume(parseInt(slider.value, 10) + 5); });
  }

  // ------------------------------------------------------------------
  // Playlists
  // ------------------------------------------------------------------
  function loadPlaylists() {
    playlistsLoading = true;
    request('GET', '/api/spotify/library/playlists?limit=200', undefined, function (ok, data) {
      playlistsLoading = false;
      if (!ok || !data || !data.items) { return; }
      playlistsLoaded = true;
      renderPlaylists(data.items);
    });
  }

  function renderPlaylists(items) {
    var box = $('lists');
    box.innerHTML = '';
    if (!items.length) {
      box.innerHTML = '<p class="hint">Keine Playlists im verbundenen Spotify-Konto gefunden.</p>';
      return;
    }
    for (var i = 0; i < items.length; i++) {
      box.appendChild(playlistRow(items[i]));
    }
    markPlayingPlaylist();
  }

  function playlistRow(pl) {
    var row = document.createElement('div');
    row.className = 'list-item';
    row.setAttribute('data-uri', pl.uri);

    var img;
    if (pl.image_url) {
      img = document.createElement('img');
      img.src = pl.image_url;
    } else {
      img = document.createElement('div');
      img.textContent = (pl.name || '?').charAt(0).toUpperCase();
    }
    img.className = 'list-img';
    row.appendChild(img);

    var text = document.createElement('div');
    text.className = 'list-text';
    var name = document.createElement('div');
    name.className = 'list-name';
    name.textContent = pl.name;
    var sub = document.createElement('div');
    sub.className = 'list-sub';
    sub.textContent = pl.length + ' Titel';
    text.appendChild(name);
    text.appendChild(sub);
    row.appendChild(text);

    onTap(row, function () { playPlaylist(pl); });
    return row;
  }

  function playPlaylist(pl) {
    toast('Starte „' + pl.name + '“ …');
    var shuffle = !!(currentStatus() && currentStatus().shuffle_context);
    // Zufall vor dem Start setzen, dann beginnt die Playlist an zufälliger Stelle.
    request('POST', '/api/spotify/player/shuffle_context', { shuffle_context: shuffle }, function () {
      spotify('player/play', { uri: pl.uri });
    });
  }

  function markPlayingPlaylist() {
    var st = currentStatus();
    var uri = st && st.context_uri;
    var rows = $('lists').childNodes;
    for (var i = 0; i < rows.length; i++) {
      if (rows[i].getAttribute) {
        toggleClass(rows[i], 'playing', !!uri && rows[i].getAttribute('data-uri') === uri);
      }
    }
  }

  // ------------------------------------------------------------------
  // Start
  // ------------------------------------------------------------------
  function bindControls() {
    onTap($('btn-play'), function () { spotify('player/playpause'); });
    onTap($('btn-next'), function () { spotify('player/next'); });
    onTap($('btn-prev'), function () { spotify('player/prev'); });
    onTap($('btn-shuffle'), function () {
      var st = currentStatus();
      spotify('player/shuffle_context', { shuffle_context: !(st && st.shuffle_context) });
    });
    onTap($('lists-reload'), function () {
      playlistsLoaded = false;
      $('lists').innerHTML = '<p class="hint">Lade …</p>';
      loadPlaylists();
    });
    // Seitenweises "Gummiband"-Scrollen von iOS verhindern, Listen dürfen scrollen.
    document.addEventListener('touchmove', function (e) {
      var el = e.target;
      while (el && el !== document.body) {
        if (el.id === 'lists' || el.id === 'vol-slider') { return; }
        el = el.parentNode;
      }
      e.preventDefault();
    }, false);
  }

  bindControls();
  bindVolume();
  tickClock();
  poll();
  setInterval(tickClock, 1000);
  setInterval(poll, POLL_MS);
  setInterval(renderProgress, 500);
})();
