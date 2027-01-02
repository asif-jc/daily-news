// Only touch tabs we created. Return the fields the public-card parsers need.
function extract(expected, kind) {
  if (location.href !== expected || /prove your humanity|verify you are human/i.test(document.title))
    throw Error("navigation or verification");
  const reddit = kind !== "x";
  if (document.querySelector('[data-testid="icon-lock"], [aria-label="Protected account"]'))
    throw Error("protected account");
  const login = reddit ? '#expand-user-drawer-button, faceplate-tracker[noun="user_drawer"], [data-testid="user-drawer-button"]' :
    '[data-testid="AppTabBar_Profile_Link"]';
  if (!document.querySelector(login)) throw Error("sign-in unavailable");
  const tag = {reddit: "shreddit-post", replies: "shreddit-comment", x: "article"}[kind];
  const fields = {
    reddit: ["post-title", "permalink", "created-timestamp", "author", "post-type", "content-href"],
    replies: ["thingid", "parentid", "depth", "author"],
    x: []
  }[kind];
  const cards = [];
  for (const node of document.querySelectorAll(tag)) {
    if (node.hasAttribute("promoted") || node.querySelector('[data-testid="placementTracking"]')) continue;
    const card = document.createElement(tag);
    for (const field of fields)
      if (node.hasAttribute(field)) card.setAttribute(field, node.getAttribute(field).slice(0, 2048));
    if (!reddit) {
      const link = node.querySelector("time")?.closest("a");
      if (!link) continue;
      const a = document.createElement("a");
      a.setAttribute("href", link.getAttribute("href"));
      card.append(a);
      // Display text can truncate the destination. Keep links separate from the prose.
      const targets = new Set();
      for (const anchor of node.querySelectorAll('a[href^="https://"]')) {
        const href = anchor.getAttribute("href");
        if (anchor.closest("article") !== node || href.length > 2048 || targets.has(href)) continue;
        let url;
        try {
          url = new URL(href);
        } catch {
          continue;
        }
        if (url.username || url.password || url.origin === location.origin) continue;
        const target = document.createElement("a");
        target.setAttribute("href", href);
        card.append(target);
        targets.add(href);
        if (targets.size === 8) break;
      }
    }
    const selector = {reddit: '[slot="text-body"], [slot="post-body"]', replies: '[slot="comment"]',
                      x: '[data-testid="tweetText"]'}[kind];
    const text = node.querySelector(selector);
    if (text && text.closest(tag) === node) {
      const body = document.createElement("p");
      if (reddit) body.slot = text.slot;
      else body.dataset.testid = "tweetText";
      body.textContent = text.innerText.slice(0, kind === "replies" ? 1500 : 8000);
      card.append(body);
    }
    cards.push(card.outerHTML);
    if (cards.length === 40) break;
  }
  if (kind === "reddit") window.scrollTo(0, document.documentElement.scrollHeight);
  if (kind === "x") window.scrollBy(0, innerHeight * 2);
  return cards.join("");
}

const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
async function read(url) {
  const kind = /^https:\/\/www\.reddit\.com\/r\/\w{2,21}\/new\/$/.test(url) ? "reddit" :
    /^https:\/\/www\.reddit\.com\/r\/\w{2,21}\/comments\/[a-z0-9]+\/[\w%-]*\/?$/.test(url) ? "replies" :
    /^https:\/\/x\.com\/\w{1,15}$/.test(url) ? "x" : null;
  if (!kind || /^https:\/\/x\.com\/(home|messages|i|settings|notifications|explore|compose|search|login)$/i.test(url))
    throw Error("invalid listing");
  // Hidden tabs can keep returning just the initial server-rendered Reddit cards.
  const reader = await chrome.windows.create({url, focused: false, type: "popup"});
  const [tab] = reader.tabs;
  try {
    const pages = [];
    for (let i = 0; i < (kind === "replies" ? 1 : 4); i++) {
      await wait(i ? 2000 : 8500);
      const [frame] = await chrome.scripting.executeScript({target: {tabId: tab.id}, func: extract, args: [url, kind]});
      if (typeof frame.result !== "string") throw Error("unavailable");
      pages.push(frame.result);
    }
    return pages.join("");
  } finally {
    await chrome.tabs.remove(tab.id);
  }
}

let port;
function connect() {
  if (port) return;
  const channel = chrome.runtime.connectNative("org.dailynews.reader");
  port = channel;
  channel.onDisconnect.addListener(() => { port = null; });
  channel.onMessage.addListener(async ({id, url}) => {
    let response;
    try {
      response = {html: await read(url)};
    } catch {
      response = {error: "signed listing unavailable, check sign-in or verification"};
    }
    if (port === channel) channel.postMessage({id, ...response});
  });
}
chrome.alarms.onAlarm.addListener(connect);
chrome.runtime.onStartup.addListener(connect);
chrome.runtime.onInstalled.addListener(connect);
chrome.alarms.create("reconnect", {periodInMinutes: 1});
connect();
