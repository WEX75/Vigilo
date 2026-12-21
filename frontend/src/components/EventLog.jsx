import React from 'react';
import { backendUrl } from '../api';
import { describeRule, formatDuration, ruleLabel, whyNoAlerts } from '../mapping';
import { useStore } from '../store';

const NOTIFICATION_TEXT = {
  granted: 'Notificări desktop active',
  denied: 'Notificări desktop blocate din setările browserului',
  unsupported: 'Browserul nu suportă notificări desktop',
};

const STATUS_LABELS = {
  open: 'Deschis',
  escalated: 'Escaladat',
  acknowledged: 'Preluat',
  false_alarm: 'Alarmă falsă',
  closed: 'Închis',
};

// Same actions and wording as the Telegram buttons.
const actionsFor = (snoozeSeconds) => [
  { action: 'ack', label: 'Mă ocup' },
  { action: 'false_alarm', label: 'Alarmă falsă' },
  { action: 'snooze', label: `Ignoră ${formatDuration(snoozeSeconds)}` },
];

const formatTime = (isoDate) => new Date(isoDate).toLocaleString('ro-RO', {
  day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit',
});

function IncidentItem({ incident }) {
  const resolveIncident = useStore((state) => state.resolveIncident);
  const snoozeSeconds = useStore((state) => state.status.snooze_seconds);
  const critica = incident.severity === 'high';
  const activ = incident.status === 'open' || incident.status === 'escalated';
  const snapshotUrl = incident.snapshot_url && backendUrl(incident.snapshot_url);

  return (
    <li
      className={`p-2.5 rounded-lg text-xs border ${
        critica
          ? 'bg-rose-950/50 border-rose-500/50'
          : 'bg-amber-950/30 border-amber-500/30'
      } ${activ ? '' : 'opacity-60'}`}
    >
      <div className="flex gap-3">
        {snapshotUrl && (
          <a href={snapshotUrl} target="_blank" rel="noreferrer" title="Deschide poza" className="shrink-0">
            <img
              src={snapshotUrl}
              alt={`Poza incidentului ${incident.id}`}
              loading="lazy"
              className="w-24 h-[72px] object-contain bg-black rounded border border-slate-600"
            />
          </a>
        )}
        <div className="min-w-0 flex-1">
          <div className="flex justify-between gap-2">
            <span className={`font-bold uppercase ${critica ? 'text-rose-400' : 'text-amber-400'}`}>
              {incident.rule_types.map(ruleLabel).join(', ')}
            </span>
            <span className="text-slate-300 shrink-0">{STATUS_LABELS[incident.status]}</span>
          </div>
          {incident.zone_name && (
            <div className="text-slate-200">
              Zona <strong className={critica ? 'text-rose-300' : 'text-sky-300'}>{incident.zone_name}</strong>
              , persoane: {incident.people_count}
            </div>
          )}
          {incident.description && (
            <div className="text-slate-300 italic" title="Descriere generată local, din poza incidentului">
              {incident.description}
            </div>
          )}
          <div className="text-slate-400">{formatTime(incident.opened_at)}</div>
        </div>
      </div>
      {activ && (
        <div className="flex gap-1.5 mt-2">
          {actionsFor(snoozeSeconds).map(({ action, label }) => (
            <button
              key={action}
              onClick={() => resolveIncident(incident.id, action)}
              className="flex-1 bg-slate-700 hover:bg-slate-600 text-slate-200 px-2 py-1 rounded-md font-medium transition cursor-pointer"
            >
              {label}
            </button>
          ))}
        </div>
      )}
    </li>
  );
}

export default function EventLog() {
  const reguliActive = useStore((state) => state.reguliActive);
  const zoneDesenate = useStore((state) => state.zoneDesenate);
  const stergeRegula = useStore((state) => state.stergeRegula);
  const incidents = useStore((state) => state.incidents);
  const arming = useStore((state) => state.arming);
  const armedNow = useStore((state) => state.status.armed_now);
  const connected = useStore((state) => state.connected);
  const soundReady = useStore((state) => state.soundReady);
  const soundOn = useStore((state) => state.soundOn);
  const toggleSound = useStore((state) => state.toggleSound);
  const testSiren = useStore((state) => state.testSiren);
  const notificationPermission = useStore((state) => state.notificationPermission);
  const requestNotifications = useStore((state) => state.requestNotifications);

  const warnings = [
    connected && arming && whyNoAlerts(reguliActive, arming, armedNow),
    !soundOn && 'Sunetul este oprit în acest browser: incidentele noi apar în listă, fără alarmă sonoră.',
    soundOn && !soundReady && 'Sunetul este blocat de browser până la primul click în pagină.',
  ].filter(Boolean);

  return (
    <div className="flex flex-col gap-6">
      
      {/* Secțiunea 1: Reguli Active */}
      <div className="bg-slate-800 p-5 rounded-xl border border-slate-700 shadow-xl text-slate-100">
        <div className="flex justify-between items-center mb-4">
          <h2 className="text-lg font-semibold text-white flex items-center gap-2">
            <span className="w-2 h-5 bg-sky-400 rounded-sm"></span>
            Reguli Active
          </h2>
          <span className="text-xs bg-slate-700 text-slate-300 px-2 py-0.5 rounded-full">
            {reguliActive.length} active
          </span>
        </div>
        
        {reguliActive.length === 0 ? (
          <p className="text-sm text-slate-400 italic py-3 text-center border border-dashed border-slate-700 rounded-lg">
            Nicio regulă activă momentan.
          </p>
        ) : (
          <ul className="space-y-2 max-h-44 overflow-y-auto pr-1">
            {reguliActive.map((regula) => {
              const zona = zoneDesenate.find((z) => z.id === regula.zone_id);
              const esteInterzisa = zona?.tip === 'interzisa';
              return (
                <li 
                  key={regula.id} 
                  className="bg-slate-900/80 p-2.5 rounded-lg border border-slate-700/80 text-sm flex items-center justify-between gap-2"
                >
                  <div className="flex items-start gap-2">
                    <span className={esteInterzisa ? "text-rose-400 mt-0.5" : "text-emerald-400 mt-0.5"}>●</span>
                    <div>
                      <strong className="text-emerald-400 font-semibold">{ruleLabel(regula.type)}</strong>
                      <span className="text-slate-400"> → </span>
                      <strong className={esteInterzisa ? "text-rose-400 font-semibold" : "text-sky-400 font-semibold"}>
                        {zona ? zona.nume : 'Zonă necunoscută'}
                      </strong>
                      <div className="text-xs text-slate-400">{describeRule(regula)}</div>
                    </div>
                  </div>
                  <button
                    onClick={() => stergeRegula(regula.id)}
                    title="Șterge regula"
                    className="text-slate-500 hover:text-rose-400 px-1.5 py-0.5 rounded transition cursor-pointer font-bold"
                  >
                    ✕
                  </button>
                </li>
              );
            })}
          </ul>
        )}
      </div>

      {/* Secțiunea 2: Istoric Alerte Live */}
      <div className="bg-slate-800 p-5 rounded-xl border border-slate-700 shadow-xl text-slate-100">
        <div className="flex justify-between items-center mb-4">
          <h2 className="text-lg font-semibold text-white flex items-center gap-2">
            <span className="w-2 h-5 bg-amber-400 rounded-sm"></span>
            Alerte Live
          </h2>
          <span className="text-xs bg-slate-700 text-slate-300 px-2 py-0.5 rounded-full">
            {incidents.length}
          </span>
        </div>

        <div className="flex justify-between items-center mb-3">
          <button
            role="switch"
            aria-checked={soundOn}
            onClick={toggleSound}
            className="flex items-center gap-2 text-xs font-medium text-slate-300 cursor-pointer"
          >
            <span className={`w-9 h-5 p-0.5 rounded-full transition ${soundOn ? 'bg-emerald-500' : 'bg-slate-600'}`}>
              <span className={`block w-4 h-4 rounded-full bg-white transition ${soundOn ? 'translate-x-4' : ''}`}></span>
            </span>
            {soundOn ? 'Sunet pornit' : 'Sunet oprit'}
          </button>
          <button
            onClick={testSiren}
            title="Sirena sună 3 secunde"
            className="text-xs bg-amber-500/20 hover:bg-amber-500/30 text-amber-300 border border-amber-500/40 px-2.5 py-1 rounded-md font-medium transition cursor-pointer"
          >
            Testează sunetul
          </button>
        </div>

        <div className="mb-3 text-xs">
          {notificationPermission === 'default' ? (
            <button
              onClick={requestNotifications}
              className="w-full bg-sky-500/20 hover:bg-sky-500/30 text-sky-300 border border-sky-500/40 px-2.5 py-1.5 rounded-md font-medium transition cursor-pointer"
            >
              Activează notificările desktop
            </button>
          ) : (
            <p className={notificationPermission === 'granted' ? 'text-emerald-400' : 'text-slate-400'}>
              {NOTIFICATION_TEXT[notificationPermission]}
            </p>
          )}
        </div>

        {warnings.map((warning) => (
          <p key={warning} className="text-xs text-amber-300 bg-amber-950/30 border border-amber-500/30 rounded-lg px-3 py-2 mb-2">
            {warning}
          </p>
        ))}

        {incidents.length === 0 ? (
          <p className="text-sm text-slate-400 italic py-3 text-center border border-dashed border-slate-700 rounded-lg">
            Niciun incident.
          </p>
        ) : (
          <ul className="space-y-2 max-h-96 overflow-y-auto pr-1">
            {incidents.map((incident) => <IncidentItem key={incident.id} incident={incident} />)}
          </ul>
        )}
      </div>

    </div>
  );
}
