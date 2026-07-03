"""
Component kit — a deterministic HTML/CSS translation of the design system's
components, expressed as token-backed CSS classes.

Why this exists: relying on the LLM to (a) paste the token stylesheet verbatim
and (b) hand-translate React components into HTML is unreliable — it abbreviates
the CSS (breaking every var(--token)) and emits `<Button>`/`<Badge>` JSX tags
that browsers can't render. Instead we inject this kit (plus the real token
stylesheet) into the generated page ourselves, and the model only writes plain
HTML using these classes. That makes component styling correct by construction.

The class values reference the same design tokens the real components use, so
the kit stays on-brand. Fallbacks are provided for the few tokens most likely to
be named differently across systems.
"""

from __future__ import annotations


# The CSS is derived 1:1 from the design system's component sources
# (Button.jsx, Badge.jsx, Card.jsx, Input.jsx, Avatar.jsx, StatCard.jsx,
# MetricTile.jsx, StatusPill.jsx, Tag.jsx, KeyValueRow.jsx).
COMPONENT_KIT_CSS = """
/* ============================================================
   Occams component kit — token-backed HTML/CSS translation of the
   design system components. Injected automatically; use these classes.
   ============================================================ */

/* Page scaffold */
.oc-page { padding: var(--space-8, 32px); background: var(--surface-page, #EFF4F9); min-height: 100%; }
.oc-page-header { display: flex; justify-content: space-between; align-items: flex-start; gap: 16px; margin-bottom: var(--space-6, 24px); }
.oc-page-title { font-family: var(--font-display); font-size: var(--text-2xl, 24px); font-weight: var(--weight-bold, 700); color: var(--text-heading, #0A1B2A); letter-spacing: var(--tracking-tight, -0.01em); }
.oc-page-sub { font-size: var(--text-sm, 13px); color: var(--text-subtle, #6B7280); margin-top: 4px; }
.oc-toolbar { display: flex; flex-wrap: wrap; gap: var(--space-4, 16px); align-items: flex-end; margin-bottom: var(--space-6, 24px); }
.oc-grid { display: grid; gap: var(--space-6, 24px); }
.oc-row { display: flex; gap: var(--space-6, 24px); flex-wrap: wrap; }

/* Button — from Button.jsx */
.oc-btn {
  display: inline-flex; align-items: center; justify-content: center; gap: 8px;
  font-family: var(--font-sans); font-weight: var(--weight-semibold, 600);
  font-size: var(--text-base, 14px); line-height: 1;
  padding: 11px 20px; border-radius: var(--radius-md, 8px);
  border: 1px solid transparent; cursor: pointer; white-space: nowrap;
  transition: transform .12s ease, filter .12s ease, background .12s ease;
}
.oc-btn:hover { filter: brightness(0.94); }
.oc-btn:active { transform: translateY(1px); }
.oc-btn--sm { padding: 7px 14px; font-size: var(--text-sm, 13px); border-radius: var(--radius-sm, 6px); }
.oc-btn--lg { padding: 14px 26px; font-size: var(--text-md, 15px); }
.oc-btn--primary { background: var(--brand-primary, #1080C0); color: var(--text-inverse, #fff); box-shadow: var(--shadow-xs); }
.oc-btn--accent { background: var(--brand-accent, #F07020); color: var(--text-inverse, #fff); box-shadow: var(--shadow-xs); }
.oc-btn--secondary { background: var(--surface-card, #fff); color: var(--text-body, #1f2937); border: 1px solid var(--border-strong, #cbd5e1); box-shadow: var(--shadow-xs); }
.oc-btn--ghost { background: transparent; color: var(--brand-primary, #1080C0); }
.oc-btn--link { background: transparent; color: var(--text-link, #E8651A); border: none; padding: 0; }

/* Input — from Input.jsx */
.oc-field { display: inline-flex; flex-direction: column; gap: 6px; }
.oc-label { font-size: var(--text-sm, 13px); font-weight: var(--weight-medium, 500); color: var(--text-body, #1f2937); }
.oc-input-wrap { display: flex; align-items: center; gap: 8px; background: var(--surface-card, #fff); border: 1px solid var(--border-strong, #cbd5e1); border-radius: var(--radius-md, 8px); padding: 10px 14px; transition: border-color .12s ease, box-shadow .12s ease; }
.oc-input-wrap:focus-within { border-color: var(--brand-primary, #1080C0); box-shadow: var(--focus-ring, 0 0 0 3px rgba(16,128,192,0.15)); }
.oc-input, select.oc-input { border: none; outline: none; background: transparent; width: 100%; font-family: var(--font-sans); font-size: var(--text-base, 14px); color: var(--text-strong, #0f172a); }
.oc-input::placeholder { color: var(--text-subtle, #9ca3af); }
.oc-hint { font-size: var(--text-xs, 12px); color: var(--text-subtle, #6b7280); }

/* Card — from Card.jsx */
.oc-card { background: var(--surface-card, #fff); border: 1px solid var(--border-subtle, #e5e7eb); border-radius: var(--radius-2xl, 16px); box-shadow: var(--shadow-sm); padding: var(--gutter-card, 20px); }
.oc-card--inset { background: var(--surface-subtle, #f8fafc); border: 1px solid var(--border-cool, #e2e8f0); box-shadow: none; }
.oc-card--md { box-shadow: var(--shadow-md); }
.oc-card--lg { box-shadow: var(--shadow-lg); }

/* Badge — from Badge.jsx (soft treatment) */
.oc-badge { display: inline-flex; align-items: center; gap: 5px; font-family: var(--font-sans); font-size: var(--text-xs, 12px); font-weight: var(--weight-semibold, 600); padding: 3px 9px; border-radius: var(--radius-xs, 4px); line-height: 1.4; letter-spacing: .1px; white-space: nowrap; background: var(--gray-100, #f3f4f6); color: var(--gray-600, #4b5563); }
.oc-badge--info { background: var(--info-50, #EAF4FB); color: var(--blue-700, #0C5C8B); }
.oc-badge--success { background: var(--success-50, #ECFDF5); color: var(--success-500, #16A34A); }
.oc-badge--warning { background: var(--warning-50, #FFFBEB); color: var(--warning-700, #B45309); }
.oc-badge--danger { background: var(--danger-50, #FEF2F2); color: var(--danger-500, #DC2626); }
.oc-badge--accent { background: var(--orange-50, #FEF1E9); color: var(--orange-700, #B54C10); }
.oc-badge--violet { background: var(--violet-50, #F5F3FF); color: var(--violet-500, #7C3AED); }

/* StatusPill — from StatusPill.jsx */
.oc-status { display: inline-flex; align-items: center; gap: 7px; font-family: var(--font-sans); font-size: var(--text-sm, 13px); font-weight: var(--weight-medium, 500); color: var(--text-body, #1f2937); }
.oc-status__dot { width: 8px; height: 8px; border-radius: 50%; background: var(--gray-400, #9ca3af); flex: 0 0 auto; }
.oc-status--running .oc-status__dot { background: var(--brand-primary, #1080C0); }
.oc-status--success .oc-status__dot, .oc-status--answered .oc-status__dot { background: var(--success-500, #16A34A); }
.oc-status--failed .oc-status__dot { background: var(--danger-500, #DC2626); }
.oc-status--pending .oc-status__dot { background: var(--warning-500, #F59E0B); }
.oc-status--voicemail .oc-status__dot { background: var(--violet-500, #7C3AED); }

/* Tag — from Tag.jsx */
.oc-tag { display: inline-flex; align-items: center; font-family: var(--font-sans); font-size: var(--text-2xs, 11px); font-weight: var(--weight-medium, 500); padding: 2px 7px; border-radius: var(--radius-xs, 4px); line-height: 1.5; white-space: nowrap; background: var(--surface-inset, #eef2f7); color: var(--gray-500, #6b7280); border: 1px solid transparent; }
.oc-tag--outline { padding: 2px 12px; font-weight: var(--weight-semibold, 600); background: var(--surface-card, #fff); color: var(--gray-700, #374151); border: 1px solid var(--border-strong, #cbd5e1); }

/* Avatar — from Avatar.jsx */
.oc-avatar { width: 40px; height: 40px; border-radius: var(--radius-full, 999px); display: inline-flex; align-items: center; justify-content: center; background: var(--brand-primary, #1080C0); color: var(--text-inverse, #fff); font-family: var(--font-display); font-weight: var(--weight-bold, 700); font-size: 16px; line-height: 1; overflow: hidden; flex: 0 0 auto; user-select: none; }
.oc-avatar--sm { width: 24px; height: 24px; font-size: 10px; }
.oc-avatar--lg { width: 56px; height: 56px; font-size: 22px; }
.oc-avatar img { width: 100%; height: 100%; object-fit: cover; }

/* StatCard — from StatCard.jsx */
.oc-statcard { background: var(--surface-card, #fff); border: 1px solid var(--border-subtle, #e5e7eb); border-radius: var(--radius-2xl, 16px); box-shadow: var(--shadow-sm); padding: 20px 22px; display: flex; gap: 16px; align-items: flex-start; }
.oc-statcard__icon { width: 48px; height: 48px; border-radius: var(--radius-full, 999px); display: flex; align-items: center; justify-content: center; flex: 0 0 auto; background: var(--blue-50, #EAF4FB); color: var(--blue-600, #0E6FA8); font-size: 20px; }
.oc-statcard__icon--green { background: var(--success-50, #ECFDF5); color: var(--success-500, #16A34A); }
.oc-statcard__icon--amber { background: var(--warning-50, #FFFBEB); color: var(--warning-500, #F59E0B); }
.oc-statcard__icon--red { background: var(--danger-50, #FEF2F2); color: var(--danger-500, #DC2626); }
.oc-statcard__label { font-size: var(--text-2xs, 11px); font-weight: var(--weight-bold, 700); letter-spacing: var(--tracking-wider, .06em); text-transform: uppercase; color: var(--text-muted, #6b7280); }
.oc-statcard__value { font-family: var(--font-display); font-size: var(--text-2xl, 24px); font-weight: var(--weight-extra, 800); color: var(--text-heading, #0A1B2A); line-height: 1.1; margin: 4px 0 2px; }
.oc-statcard__sub { font-size: var(--text-xs, 12px); color: var(--text-subtle, #6b7280); }

/* MetricTile — from MetricTile.jsx */
.oc-metric { background: var(--surface-subtle, #f8fafc); border: 1px solid var(--border-cool, #e2e8f0); border-radius: var(--radius-xl, 12px); padding: 20px 16px 16px; text-align: center; }
.oc-metric__value { font-family: var(--font-display); font-weight: var(--weight-bold, 700); font-size: var(--text-3xl, 30px); line-height: 1; color: var(--brand-deep, var(--blue-700, #0C5C8B)); letter-spacing: var(--tracking-tighter, -0.02em); }
.oc-metric__label { margin-top: 6px; font-size: var(--text-xs, 12px); font-weight: var(--weight-medium, 500); color: var(--text-muted, #6b7280); text-transform: uppercase; letter-spacing: var(--tracking-wide, .04em); }
.oc-metric__delta { margin-top: 6px; font-size: var(--text-xs, 12px); font-weight: var(--weight-semibold, 600); color: var(--text-subtle, #6b7280); }
.oc-metric__delta--up { color: var(--success-500, #16A34A); }
.oc-metric__delta--down { color: var(--danger-500, #DC2626); }

/* KeyValueRow — from KeyValueRow.jsx */
.oc-kv { display: flex; justify-content: space-between; align-items: flex-start; gap: 16px; padding: 10px 0; border-top: 1px solid var(--border-subtle, #e5e7eb); }
.oc-kv:first-child { border-top: none; }
.oc-kv__label { font-size: var(--text-sm, 13px); color: var(--text-muted, #6b7280); }
.oc-kv__value { font-size: var(--text-sm, 13px); font-family: var(--font-sans); font-weight: var(--weight-medium, 500); color: var(--text-strong, #0f172a); text-align: right; }
.oc-kv__value--mono { font-family: var(--font-mono); font-size: var(--text-xs, 12px); font-weight: var(--weight-regular, 400); }

/* Table (report tables, styled to match the DS surfaces) */
.oc-table { width: 100%; border-collapse: collapse; font-size: var(--text-sm, 13px); }
.oc-table thead th { text-align: left; font-size: var(--text-2xs, 11px); font-weight: var(--weight-bold, 700); text-transform: uppercase; letter-spacing: var(--tracking-wider, .06em); color: var(--text-muted, #6b7280); padding: 12px 16px; background: var(--surface-subtle, #f8fafc); border-bottom: 1px solid var(--border-subtle, #e5e7eb); white-space: nowrap; }
.oc-table tbody td { padding: 12px 16px; border-bottom: 1px solid var(--border-subtle, #eef2f7); color: var(--text-body, #1f2937); }
.oc-table tbody tr:hover td { background: var(--surface-subtle, #f8fafc); }
.oc-table tbody tr.is-selected td { background: var(--info-50, #EAF4FB); }

/* Tabs */
.oc-tabs { display: flex; gap: 4px; border-bottom: 1px solid var(--border-subtle, #e5e7eb); margin-bottom: var(--space-4, 16px); }
.oc-tab { padding: 10px 14px; font-family: var(--font-sans); font-size: var(--text-sm, 13px); font-weight: var(--weight-medium, 500); color: var(--text-subtle, #6b7280); cursor: pointer; border: none; background: none; border-bottom: 2px solid transparent; }
.oc-tab.is-active { color: var(--text-heading, #0A1B2A); border-bottom-color: var(--brand-primary, #1080C0); }

/* Pagination */
.oc-pagination { display: flex; align-items: center; gap: 8px; padding: 14px 16px; }
.oc-pagination .oc-spacer { flex: 1; }

/* States */
.oc-empty, .oc-loading { padding: 40px; text-align: center; color: var(--text-subtle, #9ca3af); font-size: var(--text-sm, 13px); }
[hidden] { display: none !important; }
"""


def component_cheatsheet() -> str:
    """Copy-paste HTML snippets so the model uses the kit correctly (no JSX)."""
    return """\
Use these EXACT HTML patterns (plain HTML, never JSX / capitalized tags):

Page content (the GLOBAL shell — left sidebar with logo + module nav, and the top
bar with Create Lead / Add Affiliate / Welcome / logout — is injected AROUND this
automatically; do NOT build a sidebar, logo, top bar, or logout button):
  <div class="oc-page">
    <div class="oc-pagehead">
      <div class="oc-pagehead__title">
        <h1>Page Title</h1><p>Optional subtitle</p>
      </div>
      <button class="oc-btn oc-btn--accent">Primary action</button>
    </div>
    <div class="oc-pagebody">
      ... toolbar (filters/search), table, pagination ...
    </div>
    ... any further sections (cards, KPI rows, detail panels) ...
  </div>

Button:      <button class="oc-btn oc-btn--primary">Save</button>
             variants: oc-btn--primary | oc-btn--accent | oc-btn--secondary | oc-btn--ghost | oc-btn--link
             sizes: add oc-btn--sm or oc-btn--lg
Input:       <div class="oc-field"><label class="oc-label">Search</label>
               <div class="oc-input-wrap"><input class="oc-input" placeholder="Search leads…"></div></div>
Select:      <div class="oc-field"><label class="oc-label">Status</label>
               <div class="oc-input-wrap"><select class="oc-input"><option>All</option></select></div></div>
Card:        <div class="oc-card"> … </div>   (variants: oc-card--inset, oc-card--md, oc-card--lg)
Badge:       <span class="oc-badge oc-badge--success">Active</span>
             tones: oc-badge--info | --success | --warning | --danger | --accent | --violet (default = neutral)
StatusPill:  <span class="oc-status oc-status--success"><span class="oc-status__dot"></span>Answered</span>
Tag:         <span class="oc-tag">via IIT2026</span>  |  <span class="oc-tag oc-tag--outline">FREE</span>
Avatar:      <span class="oc-avatar oc-avatar--sm">JD</span>   (initials; oc-avatar / oc-avatar--lg for sizes)
StatCard:    <div class="oc-statcard"><div class="oc-statcard__icon">📞</div>
               <div><div class="oc-statcard__label">Total Calls</div>
               <div class="oc-statcard__value">1,284</div><div class="oc-statcard__sub">All-time</div></div></div>
MetricTile:  <div class="oc-metric"><div class="oc-metric__value">75%</div>
               <div class="oc-metric__label">Open rate</div><div class="oc-metric__delta oc-metric__delta--up">+5%</div></div>
KeyValueRow: <div class="oc-kv"><span class="oc-kv__label">Owner</span><span class="oc-kv__value">Jane Smith</span></div>
Table:       <table class="oc-table"><thead><tr><th>Name</th>…</tr></thead><tbody><tr><td>…</td></tr></tbody></table>
Tabs:        <div class="oc-tabs"><button class="oc-tab is-active">Call Logs</button><button class="oc-tab">Email Logs</button></div>
KPI row:     <div class="oc-row"> …stat cards… </div>
"""
