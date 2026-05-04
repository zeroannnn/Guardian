import { useEffect, useState } from 'react';
import { api, type DashboardSummary, type PiEvent, type Umbrella } from '../api';
import EventTimeline from '../components/EventTimeline';
import UmbrellaCard from '../components/UmbrellaCard';

export default function DashboardPage() {
  const [summary, setSummary] = useState<DashboardSummary | null>(null);
  const [events, setEvents] = useState<PiEvent[]>([]);
  const [umbrellas, setUmbrellas] = useState<Umbrella[]>([]);
  const [error, setError] = useState('');

  async function load() {
    try {
      const [nextSummary, nextEvents, nextUmbrellas] = await Promise.all([
        api.dashboardSummary(),
        api.dashboardEvents(),
        api.dashboardUmbrellas(),
      ]);
      setSummary(nextSummary);
      setEvents(nextEvents);
      setUmbrellas(nextUmbrellas);
      setError('');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not load dashboard');
    }
  }

  useEffect(() => {
    load();
    const timer = window.setInterval(load, 4000);
    return () => window.clearInterval(timer);
  }, []);

  const cards: Array<[string, number]> = summary
    ? [
        ['Total umbrellas', summary.total_umbrellas],
        ['Visible', summary.visible_umbrellas],
        ['Verified (CLIP match)', summary.verified_umbrellas],
        ['Removed', summary.removed_umbrellas],
        ['Reported missing', summary.missing_reports],
        ['Enhanced sessions', summary.enhanced_mode_count],
        ['Events today', summary.pi_events_today],
      ]
    : [];

  return (
    <main className="page">
      <section className="dashboard-header">
        <div>
          <p className="eyebrow">Operator view</p>
          <h1>GuardianRack dashboard</h1>
          <p className="lead">Live-ish view of Ground Guardian and Exit Guardian evidence.</p>
        </div>
      </section>

      {error ? <div className="error-box">{error}</div> : null}

      <section className="summary-grid">
        {cards.map(([label, value]) => (
          <div className="summary-card" key={label}>
            <span>{label}</span>
            <strong>{value}</strong>
          </div>
        ))}
      </section>

      <div className="dashboard-grid">
        <section>
          <h2>Recent umbrellas</h2>
          <div className="stack">
            {umbrellas.length ? umbrellas.map((umbrella) => <UmbrellaCard umbrella={umbrella} key={umbrella.id} />) : <p className="muted">No umbrellas yet.</p>}
          </div>
        </section>
        <section className="card">
          <h2>Event timeline</h2>
          <EventTimeline events={events} />
        </section>
      </div>
    </main>
  );
}
