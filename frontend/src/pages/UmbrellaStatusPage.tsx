import { useEffect, useState } from 'react';
import { useParams } from 'react-router-dom';
import { api, type Umbrella } from '../api';
import EventTimeline from '../components/EventTimeline';
import ImagePreview from '../components/ImagePreview';
import StatusBadge from '../components/StatusBadge';

export default function UmbrellaStatusPage() {
  const { id } = useParams();
  const [umbrella, setUmbrella] = useState<Umbrella | null>(null);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');

  async function load() {
    if (!id) return;
    try {
      setUmbrella(await api.getUmbrella(id));
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not load umbrella');
    }
  }

  useEffect(() => {
    load();
    const timer = window.setInterval(load, 4000);
    return () => window.clearInterval(timer);
  }, [id]);

  async function reportMissing() {
    if (!id) return;
    await api.reportMissing(id);
    setMessage('Missing report opened.');
    await load();
  }

  async function close() {
    if (!id) return;
    const result = await api.closeUmbrella(id);
    setUmbrella(result);
    setMessage('Umbrella/session closed.');
  }

  if (error) return <main className="page"><div className="error-box">{error}</div></main>;
  if (!umbrella) return <main className="page"><p>Loading umbrella...</p></main>;

  const isAlarmed = umbrella.status === 'removed' || umbrella.status === 'reported_missing';
  const isVerified = umbrella.status === 'protected';
  const similarity = typeof umbrella.metadata?.similarity === 'number'
    ? (umbrella.metadata.similarity as number)
    : null;

  return (
    <main className="page">
      <section className="card">
        <div className="row-between">
          <div>
            <p className="eyebrow">Owner status</p>
            <h1>Umbrella {umbrella.id.slice(0, 8)}</h1>
          </div>
          <div className="badge-stack">
            <StatusBadge status={umbrella.status} tone={isAlarmed ? 'danger' : 'neutral'} />
            <StatusBadge
              status={isVerified ? 'Verified by CLIP match' : 'Enhanced: phone + Pi multi-modal'}
              tone="enhanced"
            />
          </div>
        </div>

        {umbrella.status === 'removed' ? (
          <div className="warning-panel">
            Your umbrella appears to have been picked up. If this was you, no action is needed.
            <button className="danger-button" onClick={reportMissing}>This wasn&apos;t me</button>
          </div>
        ) : null}

        {message ? <div className="info-box">{message}</div> : null}

        <div className="detail-grid">
          <div><strong>Evidence sources</strong><p>{umbrella.evidence_sources.join(', ') || 'waiting for Pi camera'}</p></div>
          <div><strong>Zone</strong><p>{umbrella.zone ?? 'pending'}</p></div>
          <div><strong>Check-in time</strong><p>{new Date(umbrella.checkin_time).toLocaleString()}</p></div>
          <div><strong>Removed time</strong><p>{umbrella.removed_time ? new Date(umbrella.removed_time).toLocaleString() : 'n/a'}</p></div>
          {similarity !== null ? (
            <div>
              <strong>CLIP similarity</strong>
              <p>{similarity.toFixed(3)} {isVerified ? '(verified)' : '(below threshold)'}</p>
            </div>
          ) : null}
        </div>

        <div className="image-grid">
          <ImagePreview src={umbrella.owner_photo_url} label="Owner phone photo" />
          <ImagePreview src={umbrella.scene_crop_url} label="Pi scene crop" />
        </div>

        <button className="secondary-button" onClick={close}>Close / I got it back</button>
      </section>

      <section className="card">
        <h2>Related events</h2>
        <EventTimeline events={umbrella.recent_events ?? []} />
      </section>
    </main>
  );
}
