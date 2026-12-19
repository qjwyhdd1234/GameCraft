export const VOICE_ONBOARDING_CSS = `
.mc-onb-overlay{position:fixed;inset:0;z-index:9995;display:flex;align-items:center;justify-content:center;background:rgba(10,13,20,.64);backdrop-filter:blur(26px) saturate(1.3);-webkit-backdrop-filter:blur(26px) saturate(1.3);transition:opacity 280ms ease,transform 280ms ease}
.mc-onb-overlay.is-exiting{opacity:0;transform:scale(.985);pointer-events:none}
@keyframes mcOrbPulse{0%,100%{transform:scale(1);box-shadow:0 0 0 0 rgba(129,140,248,.45),0 0 30px rgba(99,102,241,.45)}50%{transform:scale(1.06);box-shadow:0 0 0 14px rgba(129,140,248,0),0 0 44px rgba(56,189,248,.7)}}
@keyframes mcSiriGlow{0%,100%{box-shadow:0 0 0 3px rgba(56,189,248,.5),0 0 36px rgba(168,85,247,.7)}50%{box-shadow:0 0 0 12px rgba(56,189,248,.12),0 0 54px rgba(52,211,153,.8)}}
.mc-onb-card{width:620px;max-width:calc(100vw - 32px);max-height:88vh;overflow-y:auto;border-radius:22px;padding:24px 26px;background:rgba(16,20,32,.93);border:1px solid rgba(255,255,255,.13);box-shadow:0 30px 80px rgba(0,0,0,.58);color:#f1f5f9}
.mc-onb-orb{width:60px;height:60px;border-radius:999px;flex-shrink:0;background:radial-gradient(circle at 32% 30%,#93c5fd,#6366f1 55%,#312e81 100%);display:flex;align-items:center;justify-content:center;font-size:24px;cursor:pointer;border:1px solid rgba(255,255,255,.28);animation:mcOrbPulse 2.4s ease-in-out infinite}
.mc-onb-orb.is-listening{background:radial-gradient(circle at 32% 30%,#6ee7b7,#0ea5e9 55%,#4f46e5 100%)}
.mc-onb-orb.is-siri{background:radial-gradient(circle at 32% 30%,#a5f3fc,#38bdf8 40%,#a855f7 85%);animation:mcSiriGlow 1.1s ease-in-out infinite}
.mc-onb-btn{padding:8px 14px;border-radius:10px;border:1px solid rgba(255,255,255,.15);background:rgba(255,255,255,.07);color:#f1f5f9;font-size:13px;cursor:pointer}
.mc-onb-btn:hover{background:rgba(255,255,255,.14)}
.mc-onb-btn.primary{background:linear-gradient(135deg,#6366f1,#3b82f6);border-color:rgba(147,197,253,.5);font-weight:600}
.mc-onb-btn:disabled{opacity:.45;cursor:not-allowed}
.mc-onb-presets{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin:14px 0}
.mc-onb-preset{padding:12px 10px;border-radius:14px;text-align:left;cursor:pointer;background:rgba(255,255,255,.05);border:1px solid rgba(255,255,255,.12);color:#f1f5f9}
.mc-onb-preset:hover,.mc-onb-preset.is-active{background:rgba(99,102,241,.24);border-color:rgba(129,140,248,.7)}
.mc-onb-transcript{margin-top:12px;padding:10px 12px;border-radius:12px;font-size:13px;background:rgba(255,255,255,.05);border:1px solid rgba(255,255,255,.1);display:flex;align-items:center;justify-content:space-between;gap:10px}
.mc-onb-bars{display:flex;align-items:center;gap:3px;height:18px}
.mc-onb-bars span{width:3px;border-radius:99px;background:#38bdf8;transition:height 80ms ease}
.mc-onb-input{width:100%;padding:10px 14px;border-radius:12px;font-size:18px;font-weight:600;background:rgba(255,255,255,.08);border:1px solid rgba(129,140,248,.55);color:#fff;outline:none;box-sizing:border-box}
.mc-onb-progress{height:8px;border-radius:999px;background:rgba(255,255,255,.1);overflow:hidden;margin:12px 0}
.mc-onb-progress>div{height:100%;background:linear-gradient(90deg,#38bdf8,#818cf8);transition:width 260ms ease}
.mc-onb-err{margin-top:10px;padding:8px 12px;border-radius:10px;font-size:12.5px;background:rgba(225,29,72,.2);border:1px solid rgba(251,113,133,.5);color:#ffe4e6}
.mc-onb-steps{display:flex;gap:6px;margin-bottom:16px}
.mc-onb-step-dot{flex:1;height:4px;border-radius:99px;background:rgba(255,255,255,.12)}
.mc-onb-step-dot.is-done{background:#38bdf8}
.mc-onb-step-dot.is-cur{background:linear-gradient(90deg,#818cf8,#38bdf8)}
`;