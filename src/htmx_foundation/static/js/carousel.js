// Photo carousel and lightbox. The markup (ui.carousel macro) is a scroll-snap strip that swipes and
// scrolls without this file, and each slide links to its full picture; this adds the counter, previous/next,
// a thumbnail strip and a full-screen <dialog> viewer. Events are delegated and fresh carousels are enhanced
// after every htmx swap, so a refetched fragment needs no reinitialization.
(function () {
  const SWIPE_PX = 50;
  let lightbox = null;
  let current = null; // { carousel, index } while the lightbox is open
  let pushed = false; // whether opening the lightbox added a history entry (Back closes it)

  const slidesOf = (carousel) => [...carousel.querySelectorAll('.carousel-slide')];
  const trackOf = (carousel) => carousel.querySelector('.carousel-track');

  function element(tag, className, attrs = {}) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    for (const [name, value] of Object.entries(attrs)) node.setAttribute(name, value);
    return node;
  }

  function iconButton(label, glyph) {
    const button = element('button', 'icon-button', { type: 'button', 'aria-label': label, title: label });
    button.textContent = glyph;
    return button;
  }

  // Mark slide `index` as the one in view: counter, thumbnails, previous/next state.
  function select(carousel, index, { scroll = false } = {}) {
    const slides = slidesOf(carousel);
    if (!slides.length) return;
    index = Math.max(0, Math.min(slides.length - 1, index));
    carousel.dataset.index = String(index);
    const count = carousel.querySelector('.carousel-count');
    if (count) count.textContent = `${index + 1} / ${slides.length}`;
    const thumbs = [...carousel.querySelectorAll('.carousel-thumb')];
    thumbs.forEach((thumb, i) => thumb.setAttribute('aria-current', i === index ? 'true' : 'false'));
    const strip = carousel.querySelector('.carousel-thumbs');
    if (strip && thumbs[index]) {
      // Scroll the strip itself; scrollIntoView would also move the page. offsetLeft is measured from the
      // offset parent, so subtract the strip's own.
      strip.scrollTo({ left: thumbs[index].offsetLeft - strip.offsetLeft - (strip.clientWidth - thumbs[index].offsetWidth) / 2 });
    }
    const prev = carousel.querySelector('[data-carousel-step="-1"]');
    const next = carousel.querySelector('[data-carousel-step="1"]');
    if (prev) prev.disabled = index === 0;
    if (next) next.disabled = index === slides.length - 1;
    if (scroll) trackOf(carousel).scrollTo({ left: slides[index].offsetLeft - trackOf(carousel).offsetLeft });
  }

  function enhance(carousel) {
    if (carousel.dataset.enhanced) return;
    carousel.dataset.enhanced = '1';
    const slides = slidesOf(carousel);
    const track = trackOf(carousel);
    if (slides.length < 2 || !track) return; // one picture needs no controls
    const bar = element('div', 'carousel-bar');
    const prev = iconButton('Previous photo', '‹');
    const next = iconButton('Next photo', '›');
    prev.dataset.carouselStep = '-1';
    next.dataset.carouselStep = '1';
    const count = element('span', 'carousel-count', { 'aria-live': 'polite' });
    bar.append(prev, count, next);
    const thumbs = element('div', 'carousel-thumbs');
    slides.forEach((slide, i) => {
      const source = slide.dataset.thumb || slide.querySelector('img')?.getAttribute('src') || '';
      const thumb = element('button', 'carousel-thumb', { type: 'button', 'aria-label': `Photo ${i + 1} of ${slides.length}` });
      thumb.dataset.carouselGo = String(i);
      const image = element('img', '', { src: source, alt: '', loading: 'lazy' });
      thumb.append(image);
      thumbs.append(thumb);
    });
    carousel.append(bar, thumbs);
    let frame = 0;
    track.addEventListener('scroll', () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        const index = Math.round(track.scrollLeft / Math.max(1, track.clientWidth));
        if (String(index) !== carousel.dataset.index) select(carousel, index);
      });
    }, { passive: true });
    select(carousel, 0);
  }

  function enhanceAll(root = document) {
    root.querySelectorAll?.('[data-carousel]').forEach(enhance);
  }
  document.addEventListener('DOMContentLoaded', () => enhanceAll());
  document.addEventListener('htmx:afterSettle', (event) => enhanceAll(event.target));

  document.addEventListener('click', (event) => {
    const step = event.target.closest('[data-carousel-step]');
    if (step) {
      const carousel = step.closest('[data-carousel]');
      select(carousel, Number(carousel.dataset.index || 0) + Number(step.dataset.carouselStep), { scroll: true });
      return;
    }
    const go = event.target.closest('[data-carousel-go]');
    if (go) {
      select(go.closest('[data-carousel]'), Number(go.dataset.carouselGo), { scroll: true });
      return;
    }
    const open = event.target.closest('.carousel-slide > a');
    if (open && !event.metaKey && !event.ctrlKey && !event.shiftKey && event.button === 0) {
      const carousel = open.closest('[data-carousel]');
      event.preventDefault();
      show(carousel, slidesOf(carousel).indexOf(open.parentElement));
    }
  });

  function build() {
    const dialog = element('dialog', 'lightbox', { 'aria-label': 'Photo viewer' });
    const top = element('div', 'lightbox-bar');
    const count = element('span', 'lightbox-count', { 'aria-live': 'polite' });
    const close = iconButton('Close', '×');
    close.dataset.lightboxClose = '';
    top.append(count, close);
    const stage = element('div', 'lightbox-stage');
    const prev = iconButton('Previous photo', '‹');
    const next = iconButton('Next photo', '›');
    prev.dataset.lightboxStep = '-1';
    next.dataset.lightboxStep = '1';
    const image = element('img', 'lightbox-image', { alt: '', draggable: 'false' });
    stage.append(prev, image, next);
    const info = element('div', 'lightbox-info');
    dialog.append(top, stage, info);
    document.body.append(dialog);

    dialog.addEventListener('click', (event) => {
      if (event.target === dialog || event.target.closest('[data-lightbox-close]')) dialog.close();
      const step = event.target.closest('[data-lightbox-step]');
      if (step) move(Number(step.dataset.lightboxStep));
    });
    dialog.addEventListener('keydown', (event) => {
      if (event.target.closest('input, textarea, select')) return;
      if (event.key === 'ArrowLeft') { move(-1); event.preventDefault(); }
      if (event.key === 'ArrowRight') { move(1); event.preventDefault(); }
    });
    let startX = null;
    stage.addEventListener('pointerdown', (event) => { startX = event.clientX; });
    stage.addEventListener('pointerup', (event) => {
      if (startX === null) return;
      const dx = event.clientX - startX;
      startX = null;
      if (Math.abs(dx) >= SWIPE_PX) move(dx < 0 ? 1 : -1);
    });
    stage.addEventListener('pointercancel', () => { startX = null; });
    dialog.addEventListener('close', () => {
      if (current) {
        // Leave the carousel on the photo that was last viewed.
        select(current.carousel, current.index, { scroll: true });
        current = null;
      }
      if (pushed) {
        pushed = false;
        history.back();
      }
    });
    return dialog;
  }

  function render() {
    const slides = slidesOf(current.carousel);
    const slide = slides[current.index];
    const thumb = slide.querySelector('img');
    const image = lightbox.querySelector('.lightbox-image');
    image.src = slide.querySelector('a').getAttribute('href');
    image.alt = thumb?.getAttribute('alt') || '';
    lightbox.querySelector('.lightbox-count').textContent = `${current.index + 1} / ${slides.length}`;
    lightbox.querySelectorAll('[data-lightbox-step]').forEach((button) => {
      const target = current.index + Number(button.dataset.lightboxStep);
      button.disabled = target < 0 || target >= slides.length;
    });
    const info = lightbox.querySelector('.lightbox-info');
    const template = slide.querySelector('template.carousel-info');
    info.replaceChildren(...(template ? [template.content.cloneNode(true)] : []));
    // Apps that adjust a field after it is inserted (a local-time date, say) listen for this.
    lightbox.dispatchEvent(new CustomEvent('carousel:info', { bubbles: true, detail: { root: info, slide } }));
  }

  function move(step) {
    const target = current.index + step;
    if (target < 0 || target >= slidesOf(current.carousel).length) return;
    current.index = target;
    render();
  }

  function show(carousel, index) {
    lightbox = lightbox || build();
    current = { carousel, index: Math.max(0, index) };
    render();
    lightbox.showModal();
    if (!pushed) {
      // Back closes the viewer instead of leaving the page.
      history.pushState({ lightbox: true }, '');
      pushed = true;
    }
  }

  window.addEventListener('popstate', () => {
    if (lightbox?.open) {
      pushed = false; // the browser already popped our entry
      lightbox.close();
    }
  });
})();
