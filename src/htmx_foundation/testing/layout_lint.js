// Foundation whitespace and touch-target lint. TEST-ONLY: never precached or
// shipped to browsers. Load it into a page (`htmx_foundation.testing.layout_lint` does that), then:
//   window.foundationLint({coarse: false, ignore: ['hit-area']}) -> [{rule, node, detail}]
// Rules:
//   margin-in-gap   a child of a flex/grid container that has a gap also has a block margin
//   empty-box       a visible box with padding or a border but nothing visible inside
//   overflow-x      the page, or an element outside a scroller, is wider than the viewport
//   hit-area        an interactive element is under 44px (coarse) / 32px (desktop); text fields 40px (compact 36px) on coarse
//   block-gap       two adjacent blocks directly in <main> are not exactly one page gap apart
(function () {
  const CONTROLS = 'input:not([type="hidden"]), select, textarea, button, img, svg, video, canvas, iframe, hr, progress, meter, [role="img"]';
  const INTERACTIVE = 'a[href], button, select, textarea, summary, [role="button"], input:not([type="hidden"], [type="checkbox"], [type="radio"]), label:has(> input:is([type="checkbox"], [type="radio"])), .check-target';
  const TEXT_FIELD = 'select, textarea, input:not([type="hidden"], [type="checkbox"], [type="radio"], [type="button"], [type="submit"], [type="reset"], [type="file"], [type="color"], [type="range"])';
  // summary: an icon-only split-button trigger is just its CSS chevron.
  const EMPTY_OK = 'td, th, tr, thead, tbody, tfoot, table, html, body, main, option, details, dialog, summary';

  const px = (value) => parseFloat(value) || 0;
  function describe(el) {
    const id = el.id ? `#${el.id}` : '';
    const cls = typeof el.className === 'string' && el.className.trim() ? '.' + el.className.trim().split(/\s+/).slice(0, 3).join('.') : '';
    return `${el.tagName.toLowerCase()}${id}${cls}`;
  }
  function visible(el) {
    if (el.closest('[hidden], [inert]')) return false;
    // checkVisibility also excludes the contents of a closed <details>.
    if (el.checkVisibility && !el.checkVisibility({ visibilityProperty: true, contentVisibilityAuto: true })) return false;
    const style = getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 || rect.height > 0;
  }
  function hasVisibleContent(el) {
    if (el.textContent.trim()) return true;
    return Array.from(el.querySelectorAll(CONTROLS)).some(visible);
  }
  function hitSize(el) {
    const rect = el.getBoundingClientRect();
    let width = rect.width, height = rect.height;
    const before = getComputedStyle(el, '::before');
    if (before.content !== 'none' && before.position === 'absolute') {
      width = Math.max(width, px(before.width));
      height = Math.max(height, px(before.height));
    }
    return { width, height };
  }
  function inScroller(el) {
    for (let node = el.parentElement; node && node !== document.body; node = node.parentElement) {
      const style = getComputedStyle(node);
      if (/(auto|scroll)/.test(style.overflowX) && node.scrollWidth > node.clientWidth) return true;
      if (style.position === 'fixed') return true;
    }
    return false;
  }

  window.foundationLint = function ({ coarse = false, ignore = [], root = document } = {}) {
    const found = [];
    const report = (rule, el, detail) => { if (!ignore.includes(rule)) found.push({ rule, node: describe(el), detail }); };
    const all = Array.from(root.querySelectorAll('body *')).filter((el) => !el.closest('script, style, template, noscript, .visually-hidden') && visible(el));

    for (const el of all) {
      const style = getComputedStyle(el);
      if (style.position === 'absolute' || style.position === 'fixed') continue;

      // margin-in-gap
      const parent = el.parentElement;
      if (parent) {
        const parentStyle = getComputedStyle(parent);
        const flexOrGrid = /flex|grid/.test(parentStyle.display);
        const gap = Math.max(px(parentStyle.rowGap), px(parentStyle.columnGap));
        if (flexOrGrid && gap > 0 && (px(style.marginTop) !== 0 || px(style.marginBottom) !== 0)
            && style.marginTop !== 'auto' && style.marginBottom !== 'auto') {
          report('margin-in-gap', el, `margin ${style.marginTop} / ${style.marginBottom} inside a ${parentStyle.display} gap of ${gap}px`);
        }
      }

      // empty-box
      if (!el.matches(EMPTY_OK) && !el.matches(CONTROLS)) {
        const padded = ['Top', 'Right', 'Bottom', 'Left'].some((side) => px(style[`padding${side}`]) > 0);
        const bordered = ['Top', 'Right', 'Bottom', 'Left'].some((side) => px(style[`border${side}Width`]) > 0 && style[`border${side}Style`] !== 'none');
        if ((padded || bordered) && !hasVisibleContent(el)) {
          report('empty-box', el, 'has padding or a border but nothing visible inside');
        }
      }

      // hit-area. Native file pickers are exempt. A control with text is as wide as its
      // text, so only an icon-only control is also held to a minimum width.
      if (el.matches(INTERACTIVE) && !(el.matches('a') && style.display === 'inline') && !el.matches('input[type="file"]')) {
        const { width, height } = hitSize(el);
        const field = el.matches(TEXT_FIELD);
        const compact = el.classList.contains('compact');
        const min = coarse ? (field ? (compact ? 36 : 40) : 44) : 32;
        const iconOnly = !el.textContent.trim() || el.textContent.trim().length === 1;
        const size = field || !iconOnly ? height : Math.min(width, height);
        if (size < min - 0.5) report('hit-area', el, `${Math.round(width)}x${Math.round(height)} is under ${min}px`);
      }

      // overflow-x (element level)
      const rect = el.getBoundingClientRect();
      if ((rect.right > innerWidth + 1 || rect.left < -1) && !inScroller(el)) {
        report('overflow-x', el, `spans ${Math.round(rect.left)}..${Math.round(rect.right)} in a ${innerWidth}px viewport`);
      }
    }

    // overflow-x (page level)
    if (document.documentElement.scrollWidth > innerWidth + 1) {
      report('overflow-x', document.documentElement, `page scrollWidth ${document.documentElement.scrollWidth} > ${innerWidth}`);
    }

    // block-gap: direct children of <main> sit exactly one page gap apart.
    const main = root.querySelector('main');
    if (main) {
      const expected = px(getComputedStyle(main).rowGap);
      const blocks = Array.from(main.children).filter((el) => visible(el) && !/absolute|fixed/.test(getComputedStyle(el).position));
      for (let i = 1; i < blocks.length; i += 1) {
        const gap = blocks[i].getBoundingClientRect().top - blocks[i - 1].getBoundingClientRect().bottom;
        // Blocks that share a row (side by side) have a negative or zero vertical gap and are not stacked.
        if (gap >= 0 && Math.abs(gap - expected) > 1) {
          report('block-gap', blocks[i], `${Math.round(gap * 10) / 10}px below ${describe(blocks[i - 1])}, expected ${expected}px`);
        }
      }
    }
    return found;
  };
})();
