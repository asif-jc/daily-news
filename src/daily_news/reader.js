(() => {
  const $ = selector => document.querySelector(selector);
  const main = $('main'), search = $('#search'), compact = $('#compact');
  const stories = [...document.querySelectorAll('article')];
  const tabs = [...document.querySelectorAll('nav button')];
  const groups = [...document.querySelectorAll('#topics button')];
  const labels = ['all', 'reddit', 'x', 'saved'];
  let view = 'all';
  const pressed = (button, state) => button.setAttribute('aria-pressed', String(state));
  const active = button => button.getAttribute('aria-pressed') === 'true';
  const searchable = new Map(stories.map(story => [story, story.textContent.toLowerCase()]));
  const memory = new Map();
  function read(key) {
    if (memory.has(key)) return memory.get(key);
    try { return localStorage.getItem(key); } catch { return memory.get(key); }
  }
  function store(key, value) {
    memory.set(key, value);
    try { localStorage.setItem(key, value); } catch { /* Keep session controls usable in private browsing. */ }
  }
  function icon(path) {
    return '<svg viewBox="0 0 24 24" width="19" height="19" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round"><path d="' + path + '"/></svg>';
  }
  const theme = $('#theme');
  theme.innerHTML = icon('M21 13A9 9 0 0 1 11 3a9 9 0 1 0 10 10Z');
  function applyTheme(dark) {
    pressed(theme, dark);
    document.documentElement.dataset.theme = dark ? 'dark' : 'light';
  }
  applyTheme(read('news.theme') ? read('news.theme') === 'dark' : matchMedia('(prefers-color-scheme: dark)').matches);
  theme.onclick = () => {
    applyTheme(!active(theme));
    store('news.theme', document.documentElement.dataset.theme);
  };
  const archive = $('#archive');
  if (archive) {
    document.addEventListener('click', event => { if (!archive.contains(event.target)) archive.open = false; });
    archive.onkeydown = e => { if (e.key === 'Escape') { archive.open = false; archive.querySelector('summary').focus(); } };
  }

  function expand(story, open) {
    story.classList.toggle('open', open);
    const more = story.querySelector('.more');
    more.setAttribute('aria-expanded', String(open));
    more.textContent = open ? 'Show less ↑' : 'Read more ↓';
  }
  for (const story of stories) {
    const title = story.querySelector('h2 a');
    const save = document.createElement('button');
    save.className = 'save';
    save.innerHTML = icon('M6 3h12v18l-6-4-6 4Z');
    save.setAttribute('aria-label', 'Save ' + title.textContent);
    const key = 'news.saved.' + story.id;
    pressed(save, read(key) === 'yes');
    save.onclick = () => {
      pressed(save, !active(save));
      store(key, active(save) ? 'yes' : 'no');
      filter();
    };
    story.querySelector('.byline').append(save);
    const more = document.createElement('button');
    more.className = 'more';
    more.onclick = () => {
      expand(story, !story.classList.contains('open'));
      if (story.getBoundingClientRect().top < 0) story.scrollIntoView();
    };
    const actions = document.createElement('div');
    actions.className = 'actions';
    actions.append(more);
    const social = [...story.querySelectorAll('small a')].find(a => /^(@|r\/)/.test(a.textContent));
    if (social) {
      const thread = document.createElement('a');
      thread.href = social.href;
      thread.textContent = social.textContent.startsWith('@') ? 'View post on X ↗' : 'Open Reddit thread ↗';
      actions.append(thread);
    }
    story.append(actions);
    expand(story, false);
    title.onclick = event => {
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      if (location.hash !== '#' + story.id) history.pushState(null, '', '#' + story.id);
      reveal();
    };
  }
  for (const button of groups) {
    const label = button.textContent;
    const heading = document.createElement('h2');
    heading.className = 'chapter';
    heading.textContent = label;
    heading.tabIndex = -1;
    main.append(heading);
    const items = stories.filter(story => story.dataset.group === label);
    main.append(...items);
    button.onclick = () => { heading.focus({preventScroll: true}); heading.scrollIntoView(); };
    button.update = () => {
      const count = items.filter(story => !story.hidden).length;
      button.hidden = heading.hidden = !count;
      button.dataset.count = count;
      heading.dataset.count = count;
    };
  }
  function filter() {
    const term = search.value.trim().toLowerCase();
    let visible = 0;
    for (const story of stories) {
      const match = view === 'all' || (view === 'saved' ? active(story.querySelector('.save')) :
        story.dataset.social.split(' ').includes(view));
      story.hidden = !match || !searchable.get(story).includes(term);
      if (!story.hidden) visible++;
    }
    groups.forEach(button => button.update());
    tabs.forEach((tab, i) => pressed(tab, labels[i] === view));
    $('#empty').hidden = visible > 0;
    $('#empty').textContent = view === 'saved' && !term ?
      'Use the bookmark on a story to save it in this edition on this device.' : 'No matching stories in this view.';
  }
  tabs.forEach((tab, i) => { tab.onclick = () => { view = labels[i]; filter(); }; });
  search.oninput = filter;
  compact.onclick = () => {
    pressed(compact, !active(compact));
    main.classList.toggle('compact', active(compact));
    stories.forEach(story => expand(story, false));
  };
  function reveal() {
    const story = document.getElementById(location.hash.slice(1));
    if (!story || story.tagName !== 'ARTICLE') return;
    if (story.hidden) { view = 'all'; search.value = ''; filter(); }
    expand(story, true);
    story.scrollIntoView();
  }
  const jump = $('.jump');
  if ('IntersectionObserver' in window) {
    new IntersectionObserver(([entry]) => {
      jump.hidden = entry.boundingClientRect.bottom > 0;
    }).observe($('#browse'));
  }
  document.documentElement.classList.add('enhanced');
  filter();
  window.addEventListener('hashchange', reveal);
  reveal();
})();
