import { ChangeEvent, useState } from 'react';
import { Link } from 'react-router-dom';
import { api, assetUrl } from '../api';
import StatusBadge from '../components/StatusBadge';

export default function CheckInPage() {
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [phonePhotoUrl, setPhonePhotoUrl] = useState<string | null>(null);
  const [mode, setMode] = useState<'basic' | 'enhanced' | null>(null);
  const [umbrellaId, setUmbrellaId] = useState<string | null>(null);
  const [message, setMessage] = useState<string>('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>('');

  async function startSession() {
    setBusy(true);
    setError('');
    try {
      const session = await api.createSession();
      setSessionId(session.id);
      setMessage('Session created. Add an optional phone photo or continue with Basic Protection.');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not create session');
    } finally {
      setBusy(false);
    }
  }

  async function uploadPhoto(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    if (!sessionId || !file) return;
    setBusy(true);
    setError('');
    try {
      const result = await api.uploadPhoto(sessionId, file);
      setPhonePhotoUrl(result.phone_photo_url);
      setMode('enhanced');
      setMessage('Enhanced protection enabled. Place the umbrella after registration.');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not upload photo');
    } finally {
      setBusy(false);
    }
  }

  async function register() {
    if (!sessionId) return;
    setBusy(true);
    setError('');
    try {
      const result = await api.registerUmbrella(sessionId);
      setUmbrellaId(result.umbrella_id);
      setMode(result.protection_mode === 'enhanced' ? 'enhanced' : 'basic');
      setMessage(result.message);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not register umbrella');
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="hero-grid">
      <section className="hero-card">
        <p className="eyebrow">University library entrance</p>
        <h1>Protect an unattended umbrella in under a minute.</h1>
        <p className="lead">
          Scan the QR code, choose Basic or Enhanced protection, then place the umbrella in the monitored area.
        </p>
        <button className="primary-button" onClick={startSession} disabled={busy || Boolean(sessionId)}>
          Protect my umbrella
        </button>
      </section>

      <section className="card flow-card">
        <h2>Check-in flow</h2>
        {error ? <div className="error-box">{error}</div> : null}
        {sessionId ? <p className="mono">session_id: {sessionId}</p> : <p className="muted">Create a session to start.</p>}

        {sessionId ? (
          <>
            <div className="upload-box">
              <strong>Optional: take a close-up photo for stronger protection.</strong>
              <p className="muted">Enhanced mode stores phone evidence and later fuses it with Pi scene evidence.</p>
              <input type="file" accept="image/*" capture="environment" onChange={uploadPhoto} disabled={busy || Boolean(umbrellaId)} />
            </div>
            {phonePhotoUrl ? <img className="wide-preview" src={assetUrl(phonePhotoUrl)} alt="Phone upload preview" /> : null}
            {mode === 'enhanced' ? <StatusBadge status="Enhanced protection enabled: phone + Pi multi-modal" tone="enhanced" /> : null}
            {mode === 'basic' || (!phonePhotoUrl && sessionId) ? <StatusBadge status="Basic protection: Pi camera only" tone="basic" /> : null}
            <button className="primary-button" onClick={register} disabled={busy || Boolean(umbrellaId)}>
              Register umbrella
            </button>
          </>
        ) : null}

        {message ? <div className="info-box">{message}</div> : null}
        {umbrellaId ? (
          <div className="success-panel">
            <p className="mono">umbrella_id: {umbrellaId}</p>
            <p>protection_mode: {mode}</p>
            <Link className="primary-link" to={`/umbrella/${umbrellaId}`}>Open umbrella status</Link>
          </div>
        ) : null}
      </section>
    </main>
  );
}

