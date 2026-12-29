// The message box and small page behaviors. Everything else that moves
// on the page is done by HTMX.
//
// The message box is replaced with a fresh, empty one after each send, so
// listeners are put on the whole document and check which element the
// event came from. They keep working for every new box.

// A finger, not a mouse: a phone. Its Enter key adds a line, and it has
// the Send button; focusing a box there would pop the keyboard up.
const isTouch = window.matchMedia("(pointer: coarse)").matches;

// Make the box exactly as tall as its text. CSS caps how tall it can get.
function fitToText(box) {
  box.style.height = "auto";
  const borders = box.offsetHeight - box.clientHeight;
  box.style.height = box.scrollHeight + borders + "px";
}

function showSendError(text) {
  const note = document.getElementById("send-error");
  note.textContent = text;
  note.hidden = text === "";
}

document.addEventListener("keydown", function (event) {
  if (event.target.id !== "message" || event.key !== "Enter") return;
  // Shift+Enter, or Enter on a phone: let the box add a new line.
  // isComposing: Enter is confirming an accented or foreign character.
  if (event.shiftKey || isTouch || event.isComposing) return;

  event.preventDefault(); // stop this Enter from adding a line
  const send = document.getElementById("send");
  if (event.target.value.trim() !== "" && !send.disabled) {
    event.target.form.requestSubmit(); // the same as pressing Send
  }
});

document.addEventListener("input", function (event) {
  if (event.target.id === "message") fitToText(event.target);
});

// HTMX announces each finished request with this event.
document.addEventListener("htmx:afterRequest", function (event) {
  if (event.detail.requestConfig.verb !== "post") return; // not the status checks

  const fromMessageBox = event.target.id === "composer";
  if (event.detail.successful) {
    showSendError("");
    if (fromMessageBox && !isTouch) document.getElementById("message").focus();
  } else if (event.detail.xhr?.status === 409) {
    // On a phone the chat list is its own screen, where the note can't be seen.
    const busy = "This chat is still being answered. Try again when the reply is done.";
    if (event.target.closest?.("#chat-list")) window.alert(busy);
    else showSendError(busy);
  } else if (event.target.closest?.("#chat-list")) {
    window.alert("That didn't go through. Check your connection and try again.");
  } else if (fromMessageBox) {
    showSendError("That didn't send, but your message is still in the box. " +
                  "Check your connection and press Send again. If it keeps happening, reload the page.");
  } else {
    showSendError("That didn't go through. Check your connection and try again. " +
                  "If it keeps happening, reload the page.");
  }
});

// A reply that has just arrived is shown word by word, so a lot of text
// doesn't land on the screen all at once. The reply is already finished
// and checked (the server sends it whole); this only paces how it
// appears. data-reveal on the message says how fast:
//   model  an answer the model wrote: reading pace
//   fast   one the code put together (a recipe, a list): done in about a second
// Each pace has a most it can take, so a long reply never keeps her
// waiting. Tapping, scrolling or pressing a key shows the rest at once.
const REVEAL_PACES = {
  model: { wordsPerSecond: 30, mostSeconds: 4 },
  fast: { wordsPerSecond: 150, mostSeconds: 1 },
};
const revealing = new Set(); // the reveals in progress, each a function that finishes it

// The part of the reply a piece of text is in (a line, a list item), so
// that part stays hidden, bullet and all, until its first word shows.
function blockOf(textNode, body) {
  const block = textNode.parentElement.closest("p, li, h1, h2, h3, h4, h5, h6, dt, dd, tr, pre");
  return block && body.contains(block) ? block : textNode.parentElement;
}

function reveal(message) {
  const body = message.querySelector(".message-body");
  const pace = REVEAL_PACES[message.dataset.reveal] || REVEAL_PACES.fast;
  const parts = []; // { node, text, pieces, block }, in reading order
  let finished = false;

  // Show everything as it really is, whatever state the reveal got to.
  function finish() {
    if (finished) return;
    finished = true;
    revealing.delete(finish);
    for (const part of parts) {
      part.node.nodeValue = part.text;
      part.block.classList.remove("unrevealed");
    }
    body.removeAttribute("aria-busy");
    message.removeAttribute("data-reveal");
  }

  try {
    const walker = document.createTreeWalker(body, NodeFilter.SHOW_TEXT);
    while (walker.nextNode()) {
      const node = walker.currentNode;
      // Each piece is a word with the spaces after it (and any spaces
      // the text starts with as a piece of its own).
      const pieces = node.nodeValue.match(/^\s+|\S+\s*/g) || [];
      parts.push({ node, text: node.nodeValue, pieces, block: blockOf(node, body) });
    }
    const words = parts.reduce((n, part) => n + part.pieces.length, 0);
    const seconds = Math.min(words / pace.wordsPerSecond, pace.mostSeconds);
    if (words === 0 || window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      finish();
      return;
    }
    for (const part of parts) {
      part.node.nodeValue = "";
      part.block.classList.add("unrevealed");
    }
    body.setAttribute("aria-busy", "true"); // screen readers wait for the whole reply
    message.removeAttribute("data-reveal");
    revealing.add(finish);

    const start = performance.now();
    function step(now) {
      if (finished) return;
      const target = Math.ceil(words * Math.min((now - start) / (seconds * 1000), 1)); // words to show by now
      let left = target;
      for (const part of parts) {
        if (left <= 0) break;
        const shown = Math.min(part.pieces.length, left);
        part.block.classList.remove("unrevealed");
        part.node.nodeValue = part.pieces.slice(0, shown).join("");
        left -= shown;
      }
      if (target >= words) finish(); // every word is showing
      else requestAnimationFrame(step);
    }
    requestAnimationFrame(step);
  } catch (error) {
    finish(); // never leave a reply hidden
    throw error;
  }
}

// HTMX announces new content on the page with this event.
document.addEventListener("htmx:load", function (event) {
  const element = event.detail?.elt || event.target;
  if (element?.matches?.(".message[data-reveal]")) reveal(element);
});

// Doing something on the page means she's done watching: show it all.
function finishRevealing() {
  for (const finish of [...revealing]) finish();
}
for (const name of ["pointerdown", "wheel", "touchstart", "keydown"]) {
  document.addEventListener(name, finishRevealing, { passive: true });
}

// Clicking the pencil: have the name selected, ready to type over. "toggle"
// doesn't travel up the page like most events, so this listens with
// capture (the true at the end), which sees it on the way down.
document.addEventListener("toggle", function (event) {
  if (event.target.matches?.(".rename") && event.target.open) {
    event.target.querySelector("input").select();
  }
}, true);

// When a chat opens, start at its latest message and be ready to type.
// A URL ending in #chat-list is the phone's chat list screen: leave it.
document.addEventListener("DOMContentLoaded", function () {
  if (window.location.hash) return;
  const box = document.getElementById("message");
  if (!box) return; // the sign-in and error pages have no message box

  const messages = document.querySelectorAll("#messages .message");
  if (messages.length > 0) messages[messages.length - 1].scrollIntoView();
  if (!isTouch) box.focus({ preventScroll: true });
});

// The print page (print.html, 1.3.5): open the print dialog once it has
// loaded, where "Save as PDF" is one of the printers; the button opens it
// again if it was closed.
window.addEventListener("load", function () {
  if (document.body.dataset.print === "auto") window.print();
});

document.addEventListener("click", function (event) {
  if (event.target.closest?.("#print-now")) window.print();
});
