// Accessible suggestions for <input data-combobox>. Options come from the
// input's <datalist> (value plus optional label) or, with data-suggest-url,
// from `GET <url>?q=<text>` returning JSON [{value, label?, meta?}]. Without
// JS the native datalist still works: `list` is only removed once enhanced.
// Enhancement is lazy and delegated, so HTMX-swapped inputs need no re-init.
// Choosing an option sets the value, fires input/change, and dispatches
// `combobox:select` ({detail: {value, label, meta, data}}) on the input.
// With data-combobox-multiple="," the field holds a separated list: matching
// and choosing apply only to the last token, and tokens already typed are not
// offered again.
// With data-combobox-browse (datalist options only) the field also works as a
// dropdown: focusing it, ArrowDown or its .combobox-toggle button lists every
// option, scrolled to and highlighting the current value; typing narrows the
// list, uncapped. combobox_input(..., browse=true) renders the toggle.
(function () {
  const LIMIT = 8;
  const state = new WeakMap();
  let counter = 0;
  const browses = (input) => input.hasAttribute('data-combobox-browse') && !input.dataset.suggestUrl;

  // Wraps a hand-written input, usually on its first focus. Removing a focused
  // element blurs it (the first tap would be lost), so move it with moveBefore,
  // or, where that is missing (Safari), put the focus and selection back.
  function wrap(input) {
    const wrapper = document.createElement('div');
    wrapper.className = 'combobox';
    input.before(wrapper);
    if (wrapper.moveBefore) {
      wrapper.moveBefore(input, null);
      return () => {};
    }
    const focused = document.activeElement === input;
    const { selectionStart, selectionEnd, selectionDirection } = input;
    wrapper.append(input);
    return () => {
      if (!focused) return;
      input.focus({ preventScroll: true });
      // Null on the input types that have no selection (email, number).
      if (selectionStart !== null) input.setSelectionRange(selectionStart, selectionEnd, selectionDirection);
    };
  }

  function enhance(input) {
    if (state.has(input)) return state.get(input);
    let wrapper = input.closest('.combobox');
    let refocus = () => {};
    if (!wrapper) {
      refocus = wrap(input);
      wrapper = input.parentElement;
    }
    const id = `combobox-${++counter}`;
    const list = document.createElement('ul');
    list.className = 'combobox-list';
    list.id = id;
    list.setAttribute('role', 'listbox');
    list.hidden = true;
    wrapper.append(list);
    const datalistId = input.getAttribute('list');
    input.removeAttribute('list');
    input.setAttribute('role', 'combobox');
    input.setAttribute('aria-autocomplete', 'list');
    input.setAttribute('aria-expanded', 'false');
    input.setAttribute('aria-controls', id);
    input.autocomplete = 'off';
    const entry = { list, datalistId, items: [], active: -1, timer: 0, token: 0 };
    state.set(input, entry);
    refocus();  // after state.set: its focusin comes back through here
    return entry;
  }

  function datalistItems(entry) {
    const datalist = entry.datalistId && document.getElementById(entry.datalistId);
    if (!datalist) return [];
    return Array.from(datalist.options).map((option) => ({
      value: option.value,
      label: option.label && option.label !== option.value ? option.label : '',
      meta: option.dataset.meta || '',
      data: { ...option.dataset },
    }));
  }

  // Splits the field into the text before the last separator and the token being typed.
  function tokens(input) {
    const separator = input.dataset.comboboxMultiple;
    const value = input.value;
    const cut = separator ? value.lastIndexOf(separator) : -1;
    const done = cut < 0 ? [] : value.slice(0, cut).split(separator).map((token) => token.trim().toLocaleLowerCase());
    return { prefix: cut < 0 ? '' : value.slice(0, cut + separator.length), query: value.slice(cut < 0 ? 0 : cut + separator.length).trim(), done };
  }

  function rank(items, query, done = [], limit = LIMIT) {
    const q = query.trim().toLocaleLowerCase();
    if (!q) return [];
    const starts = [], contains = [];
    for (const item of items) {
      if (done.includes(item.value.toLocaleLowerCase())) continue;
      const text = `${item.value} ${item.label}`.toLocaleLowerCase();
      if (item.value.toLocaleLowerCase().startsWith(q)) starts.push(item);
      else if (text.includes(q)) contains.push(item);
    }
    return starts.concat(contains).slice(0, limit);
  }

  function close(input, entry) {
    entry.list.hidden = true;
    entry.active = -1;
    input.setAttribute('aria-expanded', 'false');
    input.removeAttribute('aria-activedescendant');
  }

  function setActive(input, entry, index) {
    const options = entry.list.children;
    if (!options.length) return;
    entry.active = (index + options.length) % options.length;
    Array.from(options).forEach((option, i) => option.setAttribute('aria-selected', String(i === entry.active)));
    const active = options[entry.active];
    input.setAttribute('aria-activedescendant', active.id);
    active.scrollIntoView({ block: 'nearest' });
  }

  // all: the browse list, shown even when it holds only the typed value.
  function render(input, entry, items, all = false) {
    entry.items = items;
    entry.list.replaceChildren();
    const query = tokens(input).query.toLocaleLowerCase();
    // Nothing to offer when the only match is exactly what was typed.
    if (!items.length || (!all && items.length === 1 && items[0].value.toLocaleLowerCase() === query)) {
      close(input, entry);
      return;
    }
    items.forEach((item, i) => {
      const option = document.createElement('li');
      option.className = 'combobox-option';
      option.id = `${entry.list.id}-${i}`;
      option.setAttribute('role', 'option');
      option.setAttribute('aria-selected', 'false');
      const text = document.createElement('span');
      text.textContent = item.value;
      option.append(text);
      const extra = item.label || item.meta;
      if (extra) {
        const meta = document.createElement('span');
        meta.className = 'meta';
        meta.textContent = extra;
        option.append(meta);
      }
      entry.list.append(option);
    });
    entry.list.hidden = false;
    input.setAttribute('aria-expanded', 'true');
    entry.active = -1;
  }

  // Every option, the current value highlighted and scrolled to the middle of
  // the list (the list scrolls, never the page).
  function showAll(input, entry) {
    const { query, done } = tokens(input);
    const items = datalistItems(entry).filter((item) => !done.includes(item.value.toLocaleLowerCase()));
    render(input, entry, items, true);
    const q = query.toLocaleLowerCase();
    const index = q ? items.findIndex((item) => item.value.toLocaleLowerCase() === q) : -1;
    if (index < 0) return;
    const options = entry.list.children;
    entry.active = index;
    Array.from(options).forEach((option, i) => option.setAttribute('aria-selected', String(i === index)));
    const current = options[index];
    input.setAttribute('aria-activedescendant', current.id);
    entry.list.scrollTop = current.offsetTop - (entry.list.clientHeight - current.offsetHeight) / 2;
  }

  function refresh(input, entry) {
    const url = input.dataset.suggestUrl;
    const { query, done } = tokens(input);
    if (!url) {
      if (browses(input)) {
        if (query.trim()) render(input, entry, rank(datalistItems(entry), query, done, Infinity));
        else showAll(input, entry);
      } else {
        render(input, entry, rank(datalistItems(entry), query, done));
      }
      return;
    }
    clearTimeout(entry.timer);
    if (!query.trim()) { close(input, entry); return; }
    const token = ++entry.token;
    entry.timer = setTimeout(() => {
      fetch(`${url}${url.includes('?') ? '&' : '?'}q=${encodeURIComponent(query.trim())}`, { headers: { Accept: 'application/json' } })
        .then((response) => (response.ok ? response.json() : []))
        .then((items) => {
          if (token !== entry.token || document.activeElement !== input) return;
          const offered = items.filter((item) => !done.includes(String(item.value).toLocaleLowerCase()));
          render(input, entry, offered.slice(0, LIMIT).map((item) => ({ meta: '', label: '', data: {}, ...item })));
        })
        .catch(() => close(input, entry));
    }, 200);
  }

  function choose(input, entry, index) {
    const item = entry.items[index];
    if (!item) return;
    const { prefix } = tokens(input);
    input.value = prefix ? `${prefix} ${item.value}` : item.value;
    close(input, entry);
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.dispatchEvent(new Event('change', { bubbles: true }));
    input.dispatchEvent(new CustomEvent('combobox:select', { bubbles: true, detail: item }));
  }

  const target = (event) => (event.target instanceof Element ? event.target.closest('input[data-combobox]') : null);

  document.addEventListener('focusin', (event) => {
    const input = target(event);
    if (!input) return;
    const entry = enhance(input);
    if (browses(input)) showAll(input, entry);
  });
  document.addEventListener('input', (event) => {
    const input = target(event);
    if (!input || event.isTrusted === false) return;
    refresh(input, enhance(input));
  });
  document.addEventListener('keydown', (event) => {
    const input = target(event);
    if (!input) return;
    const entry = enhance(input);
    const open = !entry.list.hidden;
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      if (!open) (browses(input) ? showAll : refresh)(input, entry);
      if (entry.list.children.length || open) {
        event.preventDefault();
        setActive(input, entry, entry.active < 0 ? (event.key === 'ArrowDown' ? 0 : -1) : entry.active + (event.key === 'ArrowDown' ? 1 : -1));
      }
    } else if (event.key === 'Enter' && open && entry.active >= 0) {
      event.preventDefault();
      choose(input, entry, entry.active);
    } else if (event.key === 'Escape' && open) {
      event.preventDefault();
      event.stopPropagation();
      close(input, entry);
    }
  }, true);
  // The browse toggle opens or closes the full list. pointerdown + preventDefault
  // keeps focus where it is, so an open list is not closed by focusout first.
  const toggleOf = (event) => (event.target instanceof Element ? event.target.closest('.combobox-toggle') : null);
  document.addEventListener('pointerdown', (event) => {
    if (toggleOf(event)) event.preventDefault();
  });
  document.addEventListener('click', (event) => {
    const toggle = toggleOf(event);
    const input = toggle?.closest('.combobox')?.querySelector('input[data-combobox]');
    if (!input || input.disabled) return;
    const entry = enhance(input);
    if (!entry.list.hidden) close(input, entry);
    else if (document.activeElement === input) showAll(input, entry);
    else input.focus();  // focusin opens the list
  });
  // Mouse and pen choose on pointerdown; preventDefault keeps focus in the input. Touch chooses on click, so a
  // drag that starts on an option scrolls a long list instead of picking it; mousedown's preventDefault (the
  // compatibility event a tap fires before click) keeps focus there too.
  const optionOf = (event) => {
    const option = event.target instanceof Element ? event.target.closest('.combobox-option') : null;
    const input = option?.closest('.combobox')?.querySelector('input[data-combobox]');
    const entry = input && state.get(input);
    return entry && !entry.list.hidden ? { option, input, entry } : null;
  };
  const pick = ({ option, input, entry }) => choose(input, entry, Array.from(entry.list.children).indexOf(option));
  document.addEventListener('pointerdown', (event) => {
    const hit = optionOf(event);
    if (!hit || event.pointerType === 'touch') return;
    event.preventDefault();
    pick(hit);
  });
  document.addEventListener('mousedown', (event) => {
    if (optionOf(event)) event.preventDefault();
  });
  document.addEventListener('click', (event) => {
    const hit = optionOf(event);
    if (hit) pick(hit);
  });
  document.addEventListener('focusout', (event) => {
    const input = target(event);
    const entry = input && state.get(input);
    if (!entry || entry.list.contains(event.relatedTarget)) return;
    close(input, entry);
  });
})();
