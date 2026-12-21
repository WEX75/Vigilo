import React, { useEffect } from 'react';
import VisionViewport from './components/VisionViewport';
import ControlPanel from './components/ControlPanel';
import EventLog from './components/EventLog';
import StatsDropdown from './components/StatsDropdown';
import ArmingPanel from './components/ArmingPanel';
import SourcePanel from './components/SourcePanel';
import AlarmOverlay from './components/AlarmOverlay';
import { useStore } from './store';

function App() {
  const connect = useStore((state) => state.connect);
  const connected = useStore((state) => state.connected);
  const { fps, people } = useStore((state) => state.status);
  const error = useStore((state) => state.error);
  const dismissError = useStore((state) => state.dismissError);
  const unlockSound = useStore((state) => state.unlockSound);

  useEffect(() => connect(), [connect]);

  // Browsers keep audio blocked until the first click in the page.
  useEffect(() => {
    window.addEventListener('pointerdown', unlockSound, { once: true });
    return () => window.removeEventListener('pointerdown', unlockSound);
  }, [unlockSound]);

  let stare = { text: 'Server oprit', culoare: 'bg-rose-500' };
  if (connected && fps > 0) stare = { text: `Cameră activă: ${fps} fps, persoane: ${people}`, culoare: 'bg-emerald-500 animate-pulse' };
  else if (connected) stare = { text: 'Cameră fără semnal', culoare: 'bg-amber-500' };

  return (
    <div className="min-h-screen bg-slate-900 text-slate-100 p-6 font-sans">
      
      {/* Antetul (Header-ul) aplicației */}
      <header className="max-w-6xl mx-auto mb-8 pb-4 border-b border-slate-700 flex flex-wrap gap-4 justify-between items-center">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-emerald-400">
            VIGILO <span className="text-slate-400 font-normal text-lg">| Monitorizare Inteligentă</span>
          </h1>
          <p className="text-sm text-slate-400">Când alarma tace, camera nu doarme</p>
        </div>
        
        <div className="flex items-center gap-3">
          <StatsDropdown />
          <div className="flex items-center gap-2 bg-slate-800 px-3 py-1.5 rounded-full border border-slate-700">
            <span className={`w-2.5 h-2.5 rounded-full ${stare.culoare}`}></span>
            <span className="text-xs font-medium text-slate-300">{stare.text}</span>
          </div>
        </div>
      </header>

      {error && (
        <div role="alert" className="max-w-6xl mx-auto mb-6 flex justify-between items-center gap-4 bg-rose-950/60 border border-rose-500/50 text-rose-200 text-sm px-4 py-2.5 rounded-lg">
          <span>{error}</span>
          <button onClick={dismissError} className="font-bold hover:text-white cursor-pointer" title="Închide">✕</button>
        </div>
      )}

      {/* Conținutul principal */}
      <main className="max-w-6xl mx-auto flex flex-col lg:flex-row gap-8 justify-center items-start">
        <div className="flex flex-col gap-6">
          <VisionViewport />
          <SourcePanel />
        </div>
        
        <div className="w-full lg:w-96 flex flex-col gap-6 text-slate-900">
          <ArmingPanel />
          <ControlPanel />
          <EventLog />
        </div>
      </main>

      <AlarmOverlay />
    </div>
  );
}

export default App;
