(function () {
  'use strict';

  var POLL_INTERVAL_MS = 5000;
  var FETCH_TIMEOUT_MS = 15000;
  var BOARD_PATH = 'board.json';
  var DASH = '-';

  var state = {
    lastData: null,
    staleSince: null,
    selectedCardId: null,
    selectedProject: '',
    inFlight: false,
    lastProjectsKey: null,
    lastBoardSignature: null,
    renderedCards: []
  };

  var els = {
    statusMeta: document.getElementById('status-meta'),
    projectFilter: document.getElementById('project-filter'),
    problemBanner: document.getElementById('problem-banner'),
    staleBanner: document.getElementById('stale-banner'),
    emptyBanner: document.getElementById('empty-banner'),
    boardColumns: document.getElementById('board-columns'),
    detailPanel: document.getElementById('detail-panel'),
    detailTitle: document.getElementById('detail-title'),
    detailClose: document.getElementById('detail-close'),
    detailFields: document.getElementById('detail-fields')
  };

  function formatValue(value) {
    if (value === null || value === undefined || value === '') {
      return DASH;
    }
    return String(value);
  }

  function formatPr(value) {
    if (typeof value === 'number' && Number.isFinite(value)) {
      return '#' + String(value);
    }
    return DASH;
  }

  function formatDuration(sinceIso) {
    if (!sinceIso || typeof sinceIso !== 'string') {
      return DASH;
    }
    var ms = Date.parse(sinceIso);
    if (!Number.isFinite(ms)) {
      return DASH;
    }
    var diffSeconds = Math.max(0, Math.floor((Date.now() - ms) / 1000));
    if (diffSeconds < 60) {
      return diffSeconds + 's';
    }
    var minutes = Math.floor(diffSeconds / 60);
    if (minutes < 60) {
      return minutes + 'm';
    }
    var hours = Math.floor(minutes / 60);
    var remMinutes = minutes % 60;
    if (hours < 24) {
      return remMinutes > 0 ? hours + 'h ' + remMinutes + 'm' : hours + 'h';
    }
    var days = Math.floor(hours / 24);
    var remHours = hours % 24;
    return remHours > 0 ? days + 'd ' + remHours + 'h' : days + 'd';
  }

  function isValidBoardDocument(data) {
    if (!data || typeof data !== 'object' || Array.isArray(data)) {
      return false;
    }
    if (data.schema_version !== 1) {
      return false;
    }
    if (!Array.isArray(data.columns) || !Array.isArray(data.cards)) {
      return false;
    }
    return true;
  }

  function updateProjectOptions(cards) {
    var seen = Object.create(null);
    var projects = [];
    for (var i = 0; i < cards.length; i += 1) {
      var proj = cards[i] && cards[i].project;
      if (typeof proj === 'string' && proj !== '' && !seen[proj]) {
        seen[proj] = true;
        projects.push(proj);
      }
    }
    projects.sort();

    if (state.selectedProject && !seen[state.selectedProject]) {
      state.selectedProject = '';
    }

    var projectsKey = JSON.stringify(projects);
    if (projectsKey === state.lastProjectsKey) {
      if (els.projectFilter.value !== state.selectedProject) {
        els.projectFilter.value = state.selectedProject;
      }
      return;
    }
    state.lastProjectsKey = projectsKey;

    var options = [];
    var allOpt = document.createElement('option');
    allOpt.value = '';
    allOpt.textContent = 'All projects';
    options.push(allOpt);

    for (var j = 0; j < projects.length; j += 1) {
      var opt = document.createElement('option');
      opt.value = projects[j];
      opt.textContent = projects[j];
      options.push(opt);
    }

    els.projectFilter.replaceChildren.apply(els.projectFilter, options);
    els.projectFilter.value = state.selectedProject;
  }

  function filterCards(cards) {
    if (!state.selectedProject) {
      return cards.slice();
    }
    var filtered = [];
    for (var i = 0; i < cards.length; i += 1) {
      if (cards[i] && cards[i].project === state.selectedProject) {
        filtered.push(cards[i]);
      }
    }
    return filtered;
  }

  function makeMetaRow(label, value) {
    var labelEl = document.createElement('span');
    labelEl.className = 'card-meta-label';
    labelEl.textContent = label;

    var valueEl = document.createElement('span');
    valueEl.className = 'card-meta-value';
    valueEl.textContent = value;

    return [labelEl, valueEl];
  }

  function createCardElement(card) {
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'card-button';
    var cardId = card && card.id !== undefined ? card.id : null;
    btn.setAttribute('aria-pressed', cardId !== null && cardId === state.selectedCardId ? 'true' : 'false');

    var titleEl = document.createElement('div');
    titleEl.className = 'card-title';
    titleEl.textContent = formatValue(card && card.title);
    btn.appendChild(titleEl);

    var meta = document.createElement('div');
    meta.className = 'card-meta';

    var rows = [
      makeMetaRow('Developer', formatValue(card && card.developer)),
      makeMetaRow('Project', formatValue(card && card.project)),
      makeMetaRow('PR', formatPr(card && card.pr)),
      makeMetaRow('Repairs', formatValue(card && card.repairs))
    ];
    if (card && card.column === 'attention') {
      var stepRow = makeMetaRow('Step', formatValue(card.step));
      stepRow[1].className = 'card-meta-value card-step-code';
      rows.push(stepRow);
    }
    var stepTimeRow = makeMetaRow('In step', formatDuration(card && card.since));
    rows.push(stepTimeRow);

    for (var i = 0; i < rows.length; i += 1) {
      meta.appendChild(rows[i][0]);
      meta.appendChild(rows[i][1]);
    }
    btn.appendChild(meta);

    btn.addEventListener('click', function () {
      if (state.selectedCardId === cardId) {
        state.selectedCardId = null;
      } else {
        state.selectedCardId = cardId;
      }
      render();
    });

    return {
      id: cardId,
      button: btn,
      stepTimeEl: stepTimeRow[1],
      since: card && card.since
    };
  }

  function focusCardById(cardId) {
    if (cardId === null || cardId === undefined) {
      return;
    }
    for (var i = 0; i < state.renderedCards.length; i += 1) {
      if (state.renderedCards[i].id === cardId) {
        try {
          state.renderedCards[i].button.focus({ preventScroll: true });
        } catch (err) {
          state.renderedCards[i].button.focus();
        }
        return;
      }
    }
  }

  function computeBoardSignature(columns, filteredCards, selectedProject) {
    return JSON.stringify({
      columns: columns,
      cards: filteredCards,
      selectedProject: selectedProject
    });
  }

  function renderDetailPanel(filteredCards) {
    if (state.selectedCardId === null) {
      els.detailPanel.hidden = true;
      els.detailFields.replaceChildren();
      return;
    }

    var selected = null;
    for (var i = 0; i < filteredCards.length; i += 1) {
      if (filteredCards[i] && filteredCards[i].id === state.selectedCardId) {
        selected = filteredCards[i];
        break;
      }
    }

    if (!selected) {
      state.selectedCardId = null;
      els.detailPanel.hidden = true;
      els.detailFields.replaceChildren();
      return;
    }

    els.detailTitle.textContent = formatValue(selected.title);
    var entries = [
      ['ID', formatValue(selected.id)],
      ['Title', formatValue(selected.title)],
      ['Column', formatValue(selected.column)],
      ['Step', formatValue(selected.step)],
      ['Since', formatValue(selected.since)],
      ['Updated', formatValue(selected.updated_at)],
      ['Developer', formatValue(selected.developer)],
      ['Model', formatValue(selected.model)],
      ['Project', formatValue(selected.project)],
      ['PR', formatPr(selected.pr)],
      ['Repairs', formatValue(selected.repairs)],
      ['Note', formatValue(selected.note)]
    ];

    var nodes = [];
    for (var j = 0; j < entries.length; j += 1) {
      var dt = document.createElement('dt');
      dt.textContent = entries[j][0];
      var dd = document.createElement('dd');
      dd.textContent = entries[j][1];
      nodes.push(dt, dd);
    }

    els.detailFields.replaceChildren.apply(els.detailFields, nodes);
    els.detailPanel.hidden = false;
  }

  function renderBanners(data, filteredCards) {
    if (data && data.problem !== null && data.problem !== undefined && data.problem !== '') {
      els.problemBanner.textContent = 'Problem: ' + String(data.problem);
      els.problemBanner.hidden = false;
    } else {
      els.problemBanner.textContent = '';
      els.problemBanner.hidden = true;
    }

    if (state.staleSince) {
      if (data) {
        els.staleBanner.textContent = 'Unable to read board.json. Showing last cards; data is stale since ' + state.staleSince + '.';
      } else {
        els.staleBanner.textContent = 'Unable to read board.json since ' + state.staleSince + '.';
      }
      els.staleBanner.hidden = false;
    } else {
      els.staleBanner.textContent = '';
      els.staleBanner.hidden = true;
    }

    if (data && data.cards.length === 0) {
      els.emptyBanner.textContent = 'There is no Task yet.';
      els.emptyBanner.hidden = false;
    } else if (data && filteredCards.length === 0) {
      els.emptyBanner.textContent = 'No tasks match the selected project.';
      els.emptyBanner.hidden = false;
    } else {
      els.emptyBanner.textContent = '';
      els.emptyBanner.hidden = true;
    }
  }

  function render() {
    var data = state.lastData;
    if (!data) {
      els.statusMeta.textContent = 'Unavailable';
      els.boardColumns.replaceChildren();
      state.lastBoardSignature = null;
      state.renderedCards = [];
      renderBanners(null, []);
      renderDetailPanel([]);
      return;
    }

    els.statusMeta.textContent = 'Generated: ' + formatValue(data.generated_at);
    updateProjectOptions(data.cards);

    var filteredCards = filterCards(data.cards);
    renderBanners(data, filteredCards);

    var boardSignature = computeBoardSignature(data.columns, filteredCards, state.selectedProject);
    if (boardSignature === state.lastBoardSignature) {
      for (var r = 0; r < state.renderedCards.length; r += 1) {
        var entry = state.renderedCards[r];
        var isPressed = entry.id !== null && entry.id === state.selectedCardId;
        entry.button.setAttribute('aria-pressed', isPressed ? 'true' : 'false');
        entry.stepTimeEl.textContent = formatDuration(entry.since);
      }
      renderDetailPanel(filteredCards);
      return;
    }

    var activeEl = document.activeElement;
    var hasFocusedCard = false;
    var focusedCardId = null;
    for (var f = 0; f < state.renderedCards.length; f += 1) {
      if (state.renderedCards[f].button === activeEl) {
        hasFocusedCard = true;
        focusedCardId = state.renderedCards[f].id;
        break;
      }
    }

    var columnScrolls = Object.create(null);
    var existingColumns = els.boardColumns.querySelectorAll('.column');
    for (var c = 0; c < existingColumns.length; c += 1) {
      var colEl = existingColumns[c];
      var colKey = colEl.getAttribute('data-column');
      if (colKey !== null) {
        var listEl = colEl.querySelector('.column-cards');
        columnScrolls[colKey] = {
          colTop: colEl.scrollTop,
          colLeft: colEl.scrollLeft,
          listTop: listEl ? listEl.scrollTop : 0,
          listLeft: listEl ? listEl.scrollLeft : 0
        };
      }
    }

    var byColumn = Object.create(null);
    for (var i = 0; i < filteredCards.length; i += 1) {
      var card = filteredCards[i];
      var colKey = card && typeof card.column === 'string' ? card.column : '';
      if (!byColumn[colKey]) {
        byColumn[colKey] = [];
      }
      byColumn[colKey].push(card);
    }

    var columnEls = [];
    var nextRenderedCards = [];
    for (var j = 0; j < data.columns.length; j += 1) {
      var col = data.columns[j];
      var key = col && typeof col.key === 'string' ? col.key : '';
      var title = col && typeof col.title === 'string' ? col.title : key;
      var colCards = byColumn[key] || [];

      var section = document.createElement('section');
      section.className = 'column';
      section.setAttribute('data-column', key);
      section.setAttribute('aria-label', title);

      var header = document.createElement('div');
      header.className = 'column-header';

      var h2 = document.createElement('h2');
      h2.className = 'column-title';
      h2.textContent = title;

      var count = document.createElement('span');
      count.className = 'column-count';
      count.textContent = String(colCards.length);

      header.appendChild(h2);
      header.appendChild(count);
      section.appendChild(header);

      var list = document.createElement('div');
      list.className = 'column-cards';
      for (var k = 0; k < colCards.length; k += 1) {
        var cardEntry = createCardElement(colCards[k]);
        list.appendChild(cardEntry.button);
        nextRenderedCards.push(cardEntry);
      }
      section.appendChild(list);
      columnEls.push(section);
    }

    els.boardColumns.replaceChildren.apply(els.boardColumns, columnEls);
    state.renderedCards = nextRenderedCards;
    state.lastBoardSignature = boardSignature;

    var rebuiltColumns = els.boardColumns.querySelectorAll('.column');
    for (var s = 0; s < rebuiltColumns.length; s += 1) {
      var rebuiltCol = rebuiltColumns[s];
      var rebuiltKey = rebuiltCol.getAttribute('data-column');
      if (rebuiltKey !== null && columnScrolls[rebuiltKey]) {
        var saved = columnScrolls[rebuiltKey];
        rebuiltCol.scrollTop = saved.colTop;
        rebuiltCol.scrollLeft = saved.colLeft;
        var rebuiltList = rebuiltCol.querySelector('.column-cards');
        if (rebuiltList) {
          rebuiltList.scrollTop = saved.listTop;
          rebuiltList.scrollLeft = saved.listLeft;
        }
      }
    }

    if (hasFocusedCard) {
      focusCardById(focusedCardId);
    }

    renderDetailPanel(filteredCards);
  }

  function fetchBoard() {
    if (state.inFlight) {
      return;
    }
    state.inFlight = true;
    var controller = typeof AbortController === 'function' ? new AbortController() : null;
    var timedOut = false;
    var timeoutId = setTimeout(function () {
      timedOut = true;
      if (controller) {
        controller.abort();
      }
    }, FETCH_TIMEOUT_MS);

    var fetchOptions = { cache: 'no-store' };
    if (controller) {
      fetchOptions.signal = controller.signal;
    }

    fetch(BOARD_PATH, fetchOptions)
      .then(function (response) {
        if (!response.ok) {
          throw new Error('HTTP ' + response.status);
        }
        return response.json();
      })
      .then(function (data) {
        if (timedOut) {
          return;
        }
        if (!isValidBoardDocument(data)) {
          throw new Error('Invalid board document');
        }
        state.lastData = data;
        state.staleSince = null;
        render();
      })
      .catch(function () {
        if (!state.staleSince) {
          state.staleSince = new Date().toISOString();
        }
        render();
      })
      .finally(function () {
        clearTimeout(timeoutId);
        state.inFlight = false;
      });
  }

  els.projectFilter.addEventListener('change', function () {
    state.selectedProject = els.projectFilter.value;
    render();
  });

  els.detailClose.addEventListener('click', function () {
    var previousCardId = state.selectedCardId;
    state.selectedCardId = null;
    render();
    focusCardById(previousCardId);
  });

  document.addEventListener('keydown', function (event) {
    if (event.key === 'Escape' && state.selectedCardId !== null) {
      var fromDetailPanel = els.detailPanel.contains(document.activeElement);
      var previousCardId = state.selectedCardId;
      state.selectedCardId = null;
      render();
      if (fromDetailPanel) {
        focusCardById(previousCardId);
      }
    }
  });

  fetchBoard();
  setInterval(fetchBoard, POLL_INTERVAL_MS);
}());
