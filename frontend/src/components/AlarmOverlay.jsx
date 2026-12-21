import React from 'react';
import { backendUrl } from '../api';
import { alarmIncident } from '../alarm';
import { incidentSummary } from '../mapping';
import { useStore } from '../store';

// Full-screen red alarm, shown while a high severity incident is open or escalated.
export default function AlarmOverlay() {
  const alarm = useStore((state) => state.alarm);
  const incidents = useStore((state) => state.incidents);
  const resolveIncident = useStore((state) => state.resolveIncident);
  const silenceAlarm = useStore((state) => state.silenceAlarm);

  const incident = alarmIncident(alarm, incidents);
  if (!incident) return null;

  const { zone, rules, people, time } = incidentSummary(incident);
  const snapshotUrl = incident.snapshot_url && backendUrl(incident.snapshot_url);
  const others = alarm.ids.length - 1;

  return (
    <div
      role="alertdialog"
      aria-modal="true"
      aria-labelledby="alarm-title"
      className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-rose-950/90"
    >
      <div className="absolute inset-0 bg-rose-600/40 animate-pulse pointer-events-none" />
      <div className="relative w-full max-w-2xl bg-slate-900 border-4 border-rose-500 rounded-2xl shadow-2xl p-6 text-slate-100">
        <div className="flex justify-between items-start gap-4 mb-4">
          <div>
            <p className="text-rose-400 text-sm font-bold uppercase tracking-widest">
              Alarmă{incident.status === 'escalated' ? ' escaladată' : ''}
            </p>
            <h2 id="alarm-title" className="text-3xl font-black text-white">{rules}</h2>
          </div>
          <span className="text-2xl font-mono font-bold text-rose-300 shrink-0">{time}</span>
        </div>

        {snapshotUrl ? (
          <img
            src={snapshotUrl}
            alt={`Poza incidentului ${incident.id}`}
            className="w-full aspect-[4/3] object-contain bg-black rounded-lg border border-slate-700 mb-4"
          />
        ) : (
          <div className="w-full aspect-[4/3] flex items-center justify-center bg-black rounded-lg border border-slate-700 mb-4 text-slate-500 text-sm">
            Fără poză pentru acest incident
          </div>
        )}

        <dl className="grid grid-cols-3 gap-3 text-sm mb-5">
          <div className="bg-slate-800 rounded-lg p-3">
            <dt className="text-slate-400 text-xs">Zonă</dt>
            <dd className="font-semibold text-white">{zone}</dd>
          </div>
          <div className="bg-slate-800 rounded-lg p-3">
            <dt className="text-slate-400 text-xs">Persoane</dt>
            <dd className="font-semibold text-white">{people ?? '-'}</dd>
          </div>
          <div className="bg-slate-800 rounded-lg p-3">
            <dt className="text-slate-400 text-xs">Ora locală</dt>
            <dd className="font-semibold text-white">{time}</dd>
          </div>
        </dl>

        <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
          <button
            onClick={() => resolveIncident(incident.id, 'ack')}
            className="bg-emerald-500 hover:bg-emerald-400 text-slate-950 font-bold py-3 rounded-xl transition cursor-pointer"
          >
            Mă ocup
          </button>
          <button
            onClick={() => resolveIncident(incident.id, 'false_alarm')}
            className="bg-slate-700 hover:bg-slate-600 text-slate-100 font-bold py-3 rounded-xl transition cursor-pointer"
          >
            Alarmă falsă
          </button>
          <button
            onClick={silenceAlarm}
            className="bg-rose-600 hover:bg-rose-500 text-white font-bold py-3 rounded-xl transition cursor-pointer"
          >
            Oprește alarma
          </button>
        </div>
        <p className="text-xs text-slate-400 mt-3">
          „Oprește alarma” oprește doar sirena din acest browser; incidentul rămâne deschis și alerta pe Telegram continuă.
          {others > 0 && ` Mai ${others === 1 ? 'sună un incident' : `sună ${others} incidente`}; „Oprește alarma” le oprește pe toate.`}
        </p>
      </div>
    </div>
  );
}
