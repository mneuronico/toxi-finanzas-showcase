// ========================================
// TOXI Finance Showcase — Interactive Script
// ========================================

// ===== Navbar =====
const navbar = document.getElementById('navbar');
window.addEventListener('scroll', () => {
  navbar.classList.toggle('scrolled', window.scrollY > 20);
}, { passive: true });

const navToggle = document.getElementById('navToggle');
const navLinks = document.getElementById('navLinks');
navToggle.addEventListener('click', () => {
  navLinks.classList.toggle('open');
  navToggle.classList.toggle('active');
});
navLinks.querySelectorAll('a').forEach(link => {
  link.addEventListener('click', () => {
    navLinks.classList.remove('open');
    navToggle.classList.remove('active');
  });
});

// ===== Smooth Scroll =====
document.querySelectorAll('a[href^="#"]').forEach(anchor => {
  anchor.addEventListener('click', function (e) {
    const target = document.querySelector(this.getAttribute('href'));
    if (target) {
      e.preventDefault();
      const y = target.getBoundingClientRect().top + window.scrollY - navbar.offsetHeight - 20;
      window.scrollTo({ top: y, behavior: 'smooth' });
    }
  });
});

// ===== Scroll Reveal =====
const revealObserver = new IntersectionObserver((entries) => {
  entries.forEach(entry => {
    if (entry.isIntersecting) {
      // Stagger children if it's a grid
      const children = entry.target.querySelectorAll('.feature-item, .screenshot-card');
      if (children.length > 0) {
        children.forEach((child, i) => {
          child.style.transitionDelay = `${i * 80}ms`;
          child.classList.add('revealed');
        });
      }
      entry.target.classList.add('revealed');
      revealObserver.unobserve(entry.target);
    }
  });
}, { threshold: 0.1, rootMargin: '0px 0px -40px 0px' });

document.querySelectorAll('.feature-item, .screenshot-card, .distro-demo, .netting-demo, .lifecycle-demo, .cta-card').forEach(el => {
  el.classList.add('reveal');
  revealObserver.observe(el);
});

// ===== Hero Mockup Animations =====
const heroObserver = new IntersectionObserver((entries) => {
  entries.forEach(entry => {
    if (entry.isIntersecting) {
      // Animate budget bars
      setTimeout(() => {
        document.querySelectorAll('.budget-fill').forEach(fill => {
          fill.style.width = fill.dataset.width + '%';
        });
      }, 800);

      // Animate counters
      setTimeout(() => {
        document.querySelectorAll('.counter').forEach(counter => {
          animateCounter(counter, 0, parseInt(counter.dataset.target), 1200);
        });
      }, 1000);

      heroObserver.unobserve(entry.target);
    }
  });
}, { threshold: 0.3 });

const heroVisual = document.querySelector('.hero-visual');
if (heroVisual) heroObserver.observe(heroVisual);

function animateCounter(el, start, end, duration) {
  const startTime = performance.now();
  function update(now) {
    const elapsed = now - startTime;
    const progress = Math.min(elapsed / duration, 1);
    const eased = 1 - Math.pow(1 - progress, 3); // ease-out cubic
    const current = Math.round(start + (end - start) * eased);
    el.textContent = current.toLocaleString();
    if (progress < 1) requestAnimationFrame(update);
  }
  requestAnimationFrame(update);
}

// ===== Payment Distribution Demo =====
const TOTAL = 10000;
const TIERS = [
  { amount: 800, members: [800] },
  { amount: 2000, members: [2000] },
  { amount: 3000, members: [3000] },
  { amount: 4200, members: [2100, 2100] },
];

let distroStep = -1;
let distroPlaying = false;
let distroTimers = [];

const poolFill = document.getElementById('poolFill');
const poolRemaining = document.getElementById('poolRemaining');
const distroTiers = document.querySelectorAll('.distro-tier');

function resetDistro() {
  distroStep = -1;
  distroPlaying = false;
  distroTimers.forEach(t => clearTimeout(t));
  distroTimers = [];

  poolFill.style.width = '100%';
  poolRemaining.textContent = '$10,000';

  distroTiers.forEach(tier => {
    tier.classList.remove('tier-active', 'tier-done');
    tier.querySelector('.tier-total').textContent = '';
    tier.querySelectorAll('.member-bar-fill').forEach(bar => { bar.style.width = '0'; });
    tier.querySelectorAll('.member-amount').forEach(amt => { amt.textContent = ''; });
  });
}

function advanceDistro() {
  distroStep++;
  if (distroStep >= TIERS.length) {
    // Mark last tier as done
    distroTiers[TIERS.length - 1].classList.remove('tier-active');
    distroTiers[TIERS.length - 1].classList.add('tier-done');
    distroPlaying = false;
    return;
  }

  // Mark previous as done
  if (distroStep > 0) {
    distroTiers[distroStep - 1].classList.remove('tier-active');
    distroTiers[distroStep - 1].classList.add('tier-done');
  }

  const tier = distroTiers[distroStep];
  const tierData = TIERS[distroStep];
  tier.classList.add('tier-active');

  // Calculate remaining pool
  let spent = 0;
  for (let i = 0; i <= distroStep; i++) spent += TIERS[i].amount;
  const remaining = TOTAL - spent;
  const poolPercent = (remaining / TOTAL) * 100;

  // Animate pool
  poolFill.style.width = poolPercent + '%';
  animateValue(poolRemaining, remaining);

  // Show tier total
  tier.querySelector('.tier-total').textContent = '$' + tierData.amount.toLocaleString();

  // Animate member bars
  const members = tier.querySelectorAll('.tier-member');
  members.forEach((member, i) => {
    const amount = tierData.members[i];
    const maxAmount = Math.max(...TIERS.map(t => Math.max(...t.members)));
    const barPercent = (amount / maxAmount) * 100;

    setTimeout(() => {
      member.querySelector('.member-bar-fill').style.width = barPercent + '%';
      member.querySelector('.member-amount').textContent = '$' + amount.toLocaleString();
    }, i * 150);
  });

  // Scroll tier into view
  tier.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
}

function animateValue(el, target) {
  const current = parseInt(el.textContent.replace(/[$,]/g, '')) || 0;
  const startTime = performance.now();
  const duration = 600;
  function update(now) {
    const progress = Math.min((now - startTime) / duration, 1);
    const eased = 1 - Math.pow(1 - progress, 3);
    const val = Math.round(current + (target - current) * eased);
    el.textContent = '$' + val.toLocaleString();
    if (progress < 1) requestAnimationFrame(update);
  }
  requestAnimationFrame(update);
}

function playDistro() {
  if (distroPlaying) return;
  if (distroStep >= TIERS.length - 1) resetDistro();
  distroPlaying = true;

  function nextStep(i) {
    if (i >= TIERS.length || !distroPlaying) { distroPlaying = false; return; }
    const timer = setTimeout(() => {
      advanceDistro();
      nextStep(i + 1);
    }, i === 0 ? 300 : 1000);
    distroTimers.push(timer);
  }
  nextStep(distroStep + 1);
}

document.getElementById('distroPlay').addEventListener('click', playDistro);
document.getElementById('distroStep').addEventListener('click', () => {
  distroPlaying = false;
  distroTimers.forEach(t => clearTimeout(t));
  distroTimers = [];
  if (distroStep >= TIERS.length - 1) resetDistro();
  else advanceDistro();
});
document.getElementById('distroReset').addEventListener('click', resetDistro);

// Auto-play on scroll
const distroObserver = new IntersectionObserver((entries) => {
  entries.forEach(entry => {
    if (entry.isIntersecting && distroStep === -1) {
      setTimeout(playDistro, 500);
      distroObserver.unobserve(entry.target);
    }
  });
}, { threshold: 0.3 });
distroObserver.observe(document.getElementById('distroDemo'));

// ===== Debt Netting Demo =====
const EDGES_INITIAL = [
  { id: 0, from: 'Mía', to: 'Leo', amount: 500 },
  { id: 1, from: 'Leo', to: 'Ana', amount: 300 },
  { id: 2, from: 'Ana', to: 'Mía', amount: 200 },
];
// Cycle minimum is $200
// After netting: Mía→Leo: $300, Leo→Ana: $100, Ana→Mía: eliminated

let nettingStep = -1;
const nettingStatus = document.getElementById('nettingStatus');
const edgesGroup = document.getElementById('edgesGroup');
const labelsGroup = document.getElementById('labelsGroup');
const nodesGroup = document.getElementById('nodesGroup');

const NETTING_STEPS = [
  {
    label: '<strong>Step 1:</strong> Three team members have debts between them — Mía owes Leo <strong>$500</strong>, Leo owes Ana <strong>$300</strong>, and Ana owes Mía <strong>$200</strong>.',
    action: showDebts,
  },
  {
    label: '<strong>Step 2:</strong> The algorithm detects a cycle: <strong>Mía → Leo → Ana → Mía</strong>. The minimum debt in the cycle is <strong>$200</strong> (Ana → Mía).',
    action: detectCycle,
    statusClass: 'status-highlight',
  },
  {
    label: '<strong>Step 3:</strong> Net <strong>$200</strong> from each edge. Ana\'s debt to Mía is <strong>completely eliminated</strong>. The other two debts are reduced.',
    action: netDebts,
    statusClass: 'status-highlight',
  },
  {
    label: '<strong>Result:</strong> 3 debts → 2 debts. One bank transfer eliminated entirely. Total money moved reduced by <strong>$600</strong>.',
    action: showResult,
    statusClass: 'status-success',
  },
];

function resetNetting() {
  nettingStep = -1;
  nettingStatus.innerHTML = 'Click <strong>Next Step</strong> to see how debt netting works';
  nettingStatus.className = 'netting-status';

  // Reset edges
  document.querySelectorAll('.debt-edge').forEach(edge => {
    edge.className.baseVal = 'debt-edge';
    edge.style.opacity = '';
  });

  // Reset labels
  document.querySelectorAll('.debt-label-group').forEach(g => g.classList.remove('visible'));
  document.querySelectorAll('.debt-label-text').forEach(t => {
    t.className.baseVal = 'debt-label-text';
  });

  // Reset label values
  document.getElementById('label-0').textContent = '$500';
  document.getElementById('label-1').textContent = '$300';
  document.getElementById('label-2').textContent = '$200';

  // Reset nodes
  document.querySelectorAll('.debt-node-group').forEach(g => g.classList.remove('cycle-node'));
}

function showDebts() {
  // Show edges with stagger
  const edges = document.querySelectorAll('.debt-edge');
  const labels = document.querySelectorAll('.debt-label-group');
  edges.forEach((edge, i) => {
    setTimeout(() => {
      edge.classList.add('visible');
      labels[i].classList.add('visible');
    }, i * 300);
  });
}

function detectCycle() {
  // Highlight all edges as cycle
  document.querySelectorAll('.debt-edge').forEach(edge => {
    edge.classList.add('cycle');
  });

  // Highlight all nodes
  document.querySelectorAll('.debt-node-group').forEach(node => {
    node.classList.add('cycle-node');
  });
}

function netDebts() {
  const edges = document.querySelectorAll('.debt-edge');
  const labels = document.querySelectorAll('.debt-label-text');

  // Edge 0: Mía→Leo: 500 → 300 (reduced)
  setTimeout(() => {
    edges[0].className.baseVal = 'debt-edge visible reduced';
    labels[0].textContent = '$300';
    labels[0].className.baseVal = 'debt-label-text amount-changed';
  }, 200);

  // Edge 1: Leo→Ana: 300 → 100 (reduced)
  setTimeout(() => {
    edges[1].className.baseVal = 'debt-edge visible reduced';
    labels[1].textContent = '$100';
    labels[1].className.baseVal = 'debt-label-text amount-changed';
  }, 600);

  // Edge 2: Ana→Mía: 200 → 0 (eliminated)
  setTimeout(() => {
    edges[2].className.baseVal = 'debt-edge visible dead';
    labels[2].textContent = '$0';
    labels[2].className.baseVal = 'debt-label-text amount-dead';
  }, 1000);

  // Remove cycle highlight from nodes
  setTimeout(() => {
    document.querySelectorAll('.debt-node-group').forEach(n => n.classList.remove('cycle-node'));
  }, 400);
}

function showResult() {
  // Final state — just update status, edges already in final state
  // Make eliminated edge fade more
  const deadEdge = document.getElementById('edge-2');
  deadEdge.style.opacity = '0.15';
}

document.getElementById('nettingNext').addEventListener('click', () => {
  nettingStep++;
  if (nettingStep >= NETTING_STEPS.length) {
    resetNetting();
    return;
  }
  const step = NETTING_STEPS[nettingStep];
  nettingStatus.innerHTML = step.label;
  nettingStatus.className = 'netting-status ' + (step.statusClass || '');
  step.action();

  // Update button text
  const btn = document.getElementById('nettingNext');
  if (nettingStep >= NETTING_STEPS.length - 1) {
    btn.textContent = 'Restart ↻';
  } else {
    btn.textContent = 'Next Step →';
  }
});

document.getElementById('nettingReset').addEventListener('click', () => {
  resetNetting();
  document.getElementById('nettingNext').textContent = 'Next Step →';
});

// Auto-play netting on scroll
const nettingObserver = new IntersectionObserver((entries) => {
  entries.forEach(entry => {
    if (entry.isIntersecting && nettingStep === -1) {
      setTimeout(() => {
        // Auto-advance through first step
        document.getElementById('nettingNext').click();
      }, 600);
      nettingObserver.unobserve(entry.target);
    }
  });
}, { threshold: 0.3 });
nettingObserver.observe(document.getElementById('nettingDemo'));

// ===== Project Lifecycle =====
const lifecycleStages = document.querySelectorAll('.lifecycle-stage');
const lifecycleDetails = document.querySelectorAll('.lifecycle-detail');
const lifecycleConnectors = document.querySelectorAll('.lifecycle-connector');
let activeStage = 0;

function setLifecycleStage(index) {
  activeStage = index;

  lifecycleStages.forEach((stage, i) => {
    stage.classList.remove('active', 'completed');
    if (i === index) stage.classList.add('active');
    else if (i < index) stage.classList.add('completed');
  });

  lifecycleConnectors.forEach((conn, i) => {
    conn.classList.toggle('filled', i < index);
  });

  lifecycleDetails.forEach((detail, i) => {
    detail.classList.toggle('visible', i === index);
  });
}

lifecycleStages.forEach((stage, i) => {
  stage.addEventListener('click', () => setLifecycleStage(i));
});

// Auto-cycle lifecycle on scroll
let lifecycleAutoPlaying = false;
let lifecycleInterval = null;

const lifecycleObserver = new IntersectionObserver((entries) => {
  entries.forEach(entry => {
    if (entry.isIntersecting && !lifecycleAutoPlaying) {
      lifecycleAutoPlaying = true;
      let step = 0;
      setLifecycleStage(0);

      lifecycleInterval = setInterval(() => {
        step++;
        if (step >= 4) {
          clearInterval(lifecycleInterval);
          return;
        }
        setLifecycleStage(step);
      }, 2000);

      lifecycleObserver.unobserve(entry.target);
    }
  });
}, { threshold: 0.3 });
lifecycleObserver.observe(document.getElementById('lifecycleDemo'));

// Stop auto-cycle on manual click
lifecycleStages.forEach(stage => {
  stage.addEventListener('click', () => {
    if (lifecycleInterval) {
      clearInterval(lifecycleInterval);
      lifecycleInterval = null;
    }
  });
});

// ===== Lightbox =====
const lightbox = document.getElementById('lightbox');
const lightboxImg = document.getElementById('lightboxImg');
const lightboxCaption = document.getElementById('lightboxCaption');
const lightboxClose = document.getElementById('lightboxClose');

document.querySelectorAll('.screenshot-link').forEach(link => {
  link.addEventListener('click', (e) => {
    e.preventDefault();
    lightboxImg.src = link.href;
    lightboxImg.alt = link.dataset.caption || '';
    lightboxCaption.textContent = link.dataset.caption || '';
    lightbox.classList.add('active');
    document.body.style.overflow = 'hidden';
  });
});

function closeLightbox() {
  lightbox.classList.remove('active');
  document.body.style.overflow = '';
}

lightboxClose.addEventListener('click', closeLightbox);
lightbox.addEventListener('click', (e) => { if (e.target === lightbox) closeLightbox(); });
document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && lightbox.classList.contains('active')) closeLightbox(); });
