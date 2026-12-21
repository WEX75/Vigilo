import React, { useState } from 'react';
import { buildRule, isPoseRule, needsForbiddenZone, RULE_FIELDS, RULE_TYPES } from '../mapping';
import { useStore } from '../store';

const formFor = (type) => ({ type, severity: isPoseRule(type) ? 'low' : 'high', ...RULE_TYPES[type].defaults });

export default function ControlPanel() {
  const zoneDesenate = useStore((state) => state.zoneDesenate);
  const adaugaRegula = useStore((state) => state.adaugaRegula);

  const [form, setForm] = useState(formFor('loiter'));
  const [zonaSelectata, setZonaSelectata] = useState('');

  const handleSalveazaRegula = async () => {
    const zona = zoneDesenate.find((z) => z.id === zonaSelectata);
    if (!zona) {
      alert("Selectează o zonă!");
      return;
    }
    // The backend ignores loiter and pose rules outside forbidden zones, so such a rule would never fire.
    if (needsForbiddenZone(form.type) && zona.tip !== 'interzisa') {
      alert(`${RULE_TYPES[form.type].label}: regula funcționează doar în zone interzise!`);
      return;
    }
    const regula = buildRule(form, zona.id);
    if (!regula) {
      alert("Verifică valorile regulii: numere pozitive, minim 2 persoane sau 2 intrări!");
      return;
    }

    if (await adaugaRegula(regula)) {
      setForm(formFor(form.type));
      setZonaSelectata('');
    }
  };

  const labelClass = 'block text-xs font-medium uppercase tracking-wider text-slate-400 mb-1.5';
  const inputClass = 'w-full bg-slate-900 text-slate-100 px-3 py-2 rounded-lg border border-slate-600 focus:outline-none focus:border-emerald-400 text-sm';

  return (
    <div className="bg-slate-800 p-5 rounded-xl border border-slate-700 shadow-xl text-slate-100">
      <h2 className="text-lg font-semibold text-white mb-4 flex items-center gap-2">
        <span className="w-2 h-5 bg-emerald-400 rounded-sm"></span>
        Editor de Reguli
      </h2>
      
      <div className="space-y-4">
        <div>
          <label htmlFor="rule-type" className={labelClass}>Ce urmărim?</label>
          <select
            id="rule-type"
            value={form.type}
            onChange={(e) => setForm(formFor(e.target.value))}
            className={inputClass}
          >
            {Object.entries(RULE_TYPES).map(([type, { label }]) => (
              <option key={type} value={type}>{label}</option>
            ))}
          </select>
        </div>

        <div>
          <label htmlFor="rule-zone" className={labelClass}>În ce zonă?</label>
          <select 
            id="rule-zone"
            value={zonaSelectata} 
            onChange={(e) => setZonaSelectata(e.target.value)}
            className={inputClass}
          >
            <option value="">-- Alege o zonă salvată --</option>
            {zoneDesenate.map((zona) => (
              <option key={zona.id} value={zona.id}>
                {zona.nume}
              </option>
            ))}
          </select>
        </div>

        <div className="grid grid-cols-2 gap-3">
          {Object.keys(RULE_TYPES[form.type].defaults).map((name) => (
            <div key={name}>
              <label htmlFor={`rule-${name}`} className={labelClass}>{RULE_FIELDS[name].label}</label>
              <input
                id={`rule-${name}`}
                type="number"
                min={RULE_FIELDS[name].min}
                value={form[name]}
                onChange={(e) => setForm({ ...form, [name]: e.target.value })}
                className={inputClass}
              />
            </div>
          ))}
          <div>
            <label htmlFor="rule-severity" className={labelClass}>Gravitate</label>
            <select
              id="rule-severity"
              value={form.severity}
              onChange={(e) => setForm({ ...form, severity: e.target.value })}
              disabled={isPoseRule(form.type)}
              title={isPoseRule(form.type) ? 'Regulile de postură sunt mereu de gravitate scăzută, fără sirenă' : undefined}
              className={`${inputClass} disabled:opacity-60`}
            >
              {!isPoseRule(form.type) && <option value="high">Ridicată (cu sunet)</option>}
              <option value="low">Scăzută</option>
            </select>
          </div>
        </div>

        <button 
          onClick={handleSalveazaRegula}
          className="w-full bg-sky-500 hover:bg-sky-600 text-slate-950 font-semibold py-2.5 rounded-lg text-sm transition cursor-pointer shadow-md"
        >
          + Creează Regula
        </button>
      </div>
    </div>
  );
}
