// ========================================
// TOXI Finanzas Showcase — Script
// ========================================

// --- Navbar scroll effect ---
const navbar = document.getElementById('navbar');
let lastScroll = 0;

window.addEventListener('scroll', () => {
  const currentScroll = window.scrollY;
  navbar.classList.toggle('scrolled', currentScroll > 20);
  lastScroll = currentScroll;
}, { passive: true });

// --- Mobile nav toggle ---
const navToggle = document.getElementById('navToggle');
const navLinks = document.getElementById('navLinks');

navToggle.addEventListener('click', () => {
  navLinks.classList.toggle('open');
  navToggle.classList.toggle('active');
});

// Close mobile nav on link click
navLinks.querySelectorAll('a').forEach(link => {
  link.addEventListener('click', () => {
    navLinks.classList.remove('open');
    navToggle.classList.remove('active');
  });
});

// --- Intersection Observer for scroll animations ---
const observerOptions = {
  threshold: 0.1,
  rootMargin: '0px 0px -50px 0px'
};

const observer = new IntersectionObserver((entries) => {
  entries.forEach(entry => {
    if (entry.isIntersecting) {
      entry.target.classList.add('animate-in');
      observer.unobserve(entry.target);
    }
  });
}, observerOptions);

// Observe all animatable elements
document.querySelectorAll(
  '.feature-card, .timeline-item, .arch-card, .screenshot-card, .highlight-card, .cta-card'
).forEach(el => {
  el.style.opacity = '0';
  el.style.transform = 'translateY(20px)';
  el.style.transition = 'opacity 0.5s ease, transform 0.5s ease';
  observer.observe(el);
});

// Add the animation class styles
const style = document.createElement('style');
style.textContent = `
  .animate-in {
    opacity: 1 !important;
    transform: translateY(0) !important;
  }
`;
document.head.appendChild(style);

// --- Stagger animations within grids ---
const grids = document.querySelectorAll('.features-grid, .arch-grid, .screenshot-grid, .highlights-grid');
grids.forEach(grid => {
  const gridObserver = new IntersectionObserver((entries) => {
    entries.forEach(entry => {
      if (entry.isIntersecting) {
        const children = entry.target.children;
        Array.from(children).forEach((child, i) => {
          child.style.transitionDelay = `${i * 80}ms`;
        });
        gridObserver.unobserve(entry.target);
      }
    });
  }, { threshold: 0.05 });
  gridObserver.observe(grid);
});

// --- Smooth scroll for anchor links ---
document.querySelectorAll('a[href^="#"]').forEach(anchor => {
  anchor.addEventListener('click', function (e) {
    const target = document.querySelector(this.getAttribute('href'));
    if (target) {
      e.preventDefault();
      const navHeight = navbar.offsetHeight;
      const targetPosition = target.getBoundingClientRect().top + window.scrollY - navHeight - 20;
      window.scrollTo({ top: targetPosition, behavior: 'smooth' });
    }
  });
});

// --- Screenshot image loading ---
// If real screenshots are added to assets/screenshots/, this will load them
const screenshotMap = {
  'ss-dashboard': 'assets/screenshots/dashboard.png',
  'ss-project': 'assets/screenshots/project-detail.png',
  'ss-debts': 'assets/screenshots/debt-netting.png',
  'ss-participant': 'assets/screenshots/participant-profile.png'
};

Object.entries(screenshotMap).forEach(([id, src]) => {
  const placeholder = document.getElementById(id);
  if (!placeholder) return;

  const img = new Image();
  img.src = src;
  img.alt = placeholder.querySelector('span')?.textContent || '';

  img.onload = () => {
    placeholder.innerHTML = '';
    placeholder.appendChild(img);
    placeholder.style.background = 'none';
  };
  // If image doesn't exist, placeholder stays — that's fine
});
