export const VOICE_ONBOARDING_CSS = `
.mc-onb-overlay{
  position:fixed;inset:0;z-index:9995;
  display:flex;align-items:center;justify-content:center;
  padding:20px;
  background:radial-gradient(ellipse at 50% 44%,rgba(245,158,11,.11) 0%,rgba(13,16,26,.78) 46%,rgba(5,7,12,.92) 100%);
  backdrop-filter:blur(28px) saturate(1.25);
  -webkit-backdrop-filter:blur(28px) saturate(1.25);
  animation:mcOnbFadeIn 520ms cubic-bezier(0.22,1,0.36,1) both;
  transition:opacity 300ms cubic-bezier(0.22,1,0.36,1),transform 300ms cubic-bezier(0.22,1,0.36,1);
  color:#f8fafc;
}
.mc-onb-overlay::before{
  content:"";position:absolute;inset:0;pointer-events:none;
  background:
    linear-gradient(rgba(255,180,67,.035) 1px,transparent 1px),
    linear-gradient(90deg,rgba(255,180,67,.035) 1px,transparent 1px);
  background-size:64px 64px;
  mask-image:radial-gradient(circle at 50% 48%,rgba(0,0,0,.55) 0%,transparent 72%);
  -webkit-mask-image:radial-gradient(circle at 50% 48%,rgba(0,0,0,.55) 0%,transparent 72%);
}
.mc-onb-overlay.is-exiting{opacity:0;transform:scale(.982);pointer-events:none}

@keyframes mcOnbFadeIn{
  from{opacity:0}
  to{opacity:1}
}
@keyframes mcOnbCardEnter{
  0%{opacity:0;transform:translateY(16px) scale(.97)}
  100%{opacity:1;transform:translateY(0) scale(1)}
}
@keyframes mcPhaseReveal{
  from{opacity:0;transform:translateY(8px)}
  to{opacity:1;transform:translateY(0)}
}
@keyframes mcPreludeTextIn{
  0%{opacity:0;transform:translateY(10px);letter-spacing:.26em}
  100%{opacity:1;transform:translateY(0);letter-spacing:.18em}
}
@keyframes mcAmberSweep{
  0%{transform:translateX(-100%)}
  100%{transform:translateX(220%)}
}

.mc-onb-prelude{
  position:relative;z-index:1;
  display:flex;flex-direction:column;align-items:center;justify-content:center;
  gap:22px;padding:32px 24px;text-align:center;
  animation:mcOnbFadeIn 420ms ease-out both;
}
.mc-onb-prelude-eyebrow{
  font-size:11px;font-weight:600;letter-spacing:.18em;text-transform:uppercase;
  color:rgba(251,191,36,.86);
  animation:mcPreludeTextIn 620ms cubic-bezier(0.22,1,0.36,1) 120ms both;
}
.mc-onb-prelude-caption{
  font-size:13.5px;color:rgba(241,245,249,.76);letter-spacing:.04em;
  animation:mcOnbFadeIn 540ms ease-out 220ms both;
}
.mc-onb-prelude-skip{
  position:fixed;right:28px;bottom:24px;z-index:2;
}

.mc-onb-card{
  position:relative;z-index:1;
  width:660px;max-width:calc(100vw - 32px);max-height:88vh;overflow-y:auto;
  border-radius:22px;padding:24px 26px 20px;
  background:linear-gradient(180deg,rgba(15,18,28,.93) 0%,rgba(11,13,20,.90) 100%);
  border:1px solid rgba(255,166,43,.22);
  box-shadow:
    0 32px 90px rgba(0,0,0,.66),
    0 0 0 1px rgba(255,255,255,.04) inset,
    0 1px 0 rgba(251,191,36,.22) inset,
    0 0 60px rgba(245,158,11,.08);
  color:#f1f5f9;
  animation:mcOnbCardEnter 560ms cubic-bezier(0.18,0.9,0.25,1) both;
}
.mc-onb-card::before,
.mc-onb-card::after{
  content:"";position:absolute;width:16px;height:16px;pointer-events:none;
  border-color:rgba(251,191,36,.42);border-style:solid;
}
.mc-onb-card::before{top:10px;left:10px;border-width:1px 0 0 1px;border-top-left-radius:6px}
.mc-onb-card::after{bottom:10px;right:10px;border-width:0 1px 1px 0;border-bottom-right-radius:6px}

.mc-onb-steps{display:flex;gap:7px;margin-bottom:18px}
.mc-onb-step-dot{
  position:relative;flex:1;height:3px;border-radius:99px;
  background:rgba(255,255,255,.11);overflow:hidden;
  transition:background 260ms ease;
}
.mc-onb-step-dot.is-done{background:linear-gradient(90deg,rgba(245,158,11,.75),rgba(251,191,36,.95))}
.mc-onb-step-dot.is-cur{
  background:linear-gradient(90deg,#f59e0b,#fbbf24);
  box-shadow:0 0 12px rgba(245,158,11,.5);
}
.mc-onb-step-dot.is-cur::after{
  content:"";position:absolute;inset:0;width:45%;
  background:linear-gradient(90deg,transparent,rgba(255,255,255,.55),transparent);
  animation:mcAmberSweep 2.4s ease-in-out infinite;
}

.mc-onb-header{
  display:flex;align-items:center;gap:16px;margin-bottom:16px;
}
.mc-onb-orb-slot{
  flex-shrink:0;display:flex;align-items:center;justify-content:center;
  width:118px;height:118px;overflow:visible;
}
.mc-onb-header-meta{flex:1;min-width:0}
.mc-onb-eyebrow{
  display:inline-flex;align-items:center;gap:6px;
  font-size:10.5px;font-weight:600;letter-spacing:.14em;text-transform:uppercase;
  color:rgba(251,191,36,.85);margin-bottom:5px;
}
.mc-onb-title{
  font-size:18.5px;font-weight:700;letter-spacing:-.01em;color:#f8fafc;line-height:1.3;
}
.mc-onb-subtitle{
  font-size:12.5px;color:rgba(226,232,240,.7);margin-top:5px;line-height:1.45;
}
.mc-onb-header-actions{
  display:flex;align-items:center;gap:6px;flex-shrink:0;
}

.mc-onb-toolbar{
  display:flex;align-items:center;justify-content:space-between;gap:10px;
  margin-bottom:16px;padding:7px 10px 7px 12px;border-radius:12px;
  background:rgba(255,166,43,.05);
  border:1px solid rgba(255,166,43,.16);
}
.mc-onb-voice-label{
  display:inline-flex;align-items:center;gap:6px;
  font-size:11.5px;font-weight:500;color:rgba(253,230,138,.86);white-space:nowrap;
}
.mc-onb-voice-pill{
  display:inline-flex;align-items:center;gap:6px;flex:1;justify-content:flex-end;min-width:0;
}
.mc-onb-voice-select{
  height:28px;max-width:255px;min-width:140px;padding:0 10px;border-radius:8px;
  border:1px solid rgba(255,166,43,.26);
  background:rgba(9,11,18,.82);color:#fef3c7;
  font-size:12px;outline:none;cursor:pointer;
  transition:border-color 180ms ease,background 180ms ease;
}
.mc-onb-voice-select:hover,.mc-onb-voice-select:focus-visible{
  border-color:rgba(251,191,36,.6);background:rgba(15,18,28,.95);
}

.mc-onb-phase{animation:mcPhaseReveal 320ms ease-out both}

.mc-onb-banner{
  margin-bottom:14px;padding:10px 14px;border-radius:12px;
  background:rgba(245,158,11,.12);
  border:1px solid rgba(251,191,36,.36);
  font-size:13px;color:#fef3c7;
  display:flex;align-items:center;justify-content:space-between;gap:10px;
}
.mc-onb-banner-text{display:inline-flex;align-items:center;gap:8px;min-width:0}

.mc-onb-btn{
  display:inline-flex;align-items:center;justify-content:center;gap:6px;
  padding:8px 14px;border-radius:10px;
  border:1px solid rgba(255,255,255,.14);
  background:rgba(255,255,255,.06);
  color:#f1f5f9;font-size:13px;font-weight:500;cursor:pointer;
  transition:background 160ms ease,border-color 160ms ease,transform 120ms ease,box-shadow 180ms ease;
}
.mc-onb-btn:hover:not(:disabled){
  background:rgba(255,166,43,.12);
  border-color:rgba(251,191,36,.36);
}
.mc-onb-btn:active:not(:disabled){transform:translateY(1px)}
.mc-onb-btn:focus-visible{outline:2px solid rgba(251,191,36,.58);outline-offset:2px}
.mc-onb-btn.primary{
  background:linear-gradient(135deg,#f59e0b,#ea580c);
  border-color:rgba(253,186,116,.55);
  color:#fffaf0;font-weight:600;
  text-shadow:0 1px 2px rgba(0,0,0,.28);
  box-shadow:0 6px 20px rgba(234,88,12,.28),0 1px 0 rgba(255,255,255,.22) inset;
}
.mc-onb-btn.primary:hover:not(:disabled){
  background:linear-gradient(135deg,#fbbf24,#f97316);
  border-color:rgba(254,215,170,.75);
  box-shadow:0 8px 24px rgba(245,158,11,.34),0 1px 0 rgba(255,255,255,.28) inset;
}
.mc-onb-btn.ghost{
  background:transparent;border-color:rgba(255,255,255,.08);color:rgba(226,232,240,.72);
}
.mc-onb-btn.ghost:hover:not(:disabled){
  background:rgba(255,255,255,.06);border-color:rgba(251,191,36,.28);color:#fde68a;
}
.mc-onb-btn.icon-only{padding:7px;width:32px;height:32px}
.mc-onb-btn.compact{padding:5px 10px;font-size:12px;height:28px;border-radius:8px}
.mc-onb-btn:disabled{opacity:.42;cursor:not-allowed}

.mc-onb-presets{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin:14px 0}
.mc-onb-preset{
  padding:13px 12px;border-radius:14px;text-align:left;cursor:pointer;
  background:rgba(255,255,255,.04);
  border:1px solid rgba(255,255,255,.11);
  color:#f1f5f9;
  transition:background 180ms ease,border-color 180ms ease,box-shadow 180ms ease,transform 140ms ease;
}
.mc-onb-preset:hover,.mc-onb-preset.is-active{
  background:rgba(245,158,11,.14);
  border-color:rgba(251,191,36,.58);
  box-shadow:0 0 0 1px rgba(251,191,36,.16) inset,0 8px 22px rgba(0,0,0,.22);
}
.mc-onb-preset-static{cursor:default}
.mc-onb-preset-static:hover{transform:none}

.mc-onb-input{
  width:100%;padding:10px 14px;border-radius:12px;
  font-size:16px;font-weight:600;
  background:rgba(7,9,15,.76);
  border:1px solid rgba(251,191,36,.36);
  color:#fffaf0;outline:none;box-sizing:border-box;
  transition:border-color 160ms ease,box-shadow 160ms ease;
}
.mc-onb-input::placeholder{color:rgba(148,163,184,.6);font-weight:400}
.mc-onb-input:focus{
  border-color:rgba(251,191,36,.72);
  box-shadow:0 0 0 3px rgba(245,158,11,.14);
}

.mc-onb-transcript{
  margin-top:14px;padding:10px 14px;border-radius:12px;font-size:13px;
  background:rgba(7,9,15,.64);
  border:1px solid rgba(255,166,43,.16);
  display:flex;align-items:center;justify-content:space-between;gap:12px;
}
.mc-onb-bars{display:flex;align-items:center;gap:3px;height:20px}
.mc-onb-bars span{
  width:3px;border-radius:99px;
  background:linear-gradient(180deg,#fde68a 0%,#f59e0b 65%,#ea580c 100%);
  box-shadow:0 0 6px rgba(245,158,11,.35);
  transition:height 80ms ease;
}

.mc-onb-progress{
  height:7px;border-radius:999px;
  background:rgba(255,255,255,.09);overflow:hidden;margin:12px 0;
}
.mc-onb-progress>div{
  height:100%;border-radius:999px;
  background:linear-gradient(90deg,#ea580c,#f59e0b,#fde68a);
  box-shadow:0 0 12px rgba(245,158,11,.45);
  transition:width 260ms ease;
}

.mc-onb-err{
  margin-top:10px;padding:9px 12px;border-radius:10px;font-size:12.5px;
  background:rgba(225,29,72,.16);border:1px solid rgba(251,113,133,.42);color:#ffe4e6;
}
.mc-onb-footer{
  display:flex;align-items:center;justify-content:space-between;gap:12px;
  margin-top:14px;padding-top:12px;border-top:1px solid rgba(255,255,255,.07);
}
.mc-onb-footer-hint{
  font-size:11.5px;color:rgba(148,163,184,.72);
  display:inline-flex;align-items:center;gap:5px;
}

.mc-onb-accent{color:#fbbf24}

@media (max-width:600px){
  .mc-onb-presets{grid-template-columns:1fr}
  .mc-onb-header{flex-wrap:wrap}
  .mc-onb-toolbar{flex-direction:column;align-items:stretch}
  .mc-onb-voice-pill{justify-content:space-between}
  .mc-onb-voice-select{max-width:none;flex:1}
}
@media (prefers-reduced-motion:reduce){
  .mc-onb-overlay,.mc-onb-card,.mc-onb-phase,.mc-onb-prelude,
  .mc-onb-prelude-eyebrow,.mc-onb-prelude-caption,.mc-onb-step-dot.is-cur::after{
    animation:none !important;transition-duration:120ms !important;
  }
}
`;
