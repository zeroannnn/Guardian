import { ChangeEvent, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { api, ApiError, assetUrl } from '../api';
import StatusBadge from '../components/StatusBadge';

type Step = 'identity' | 'photo' | 'register' | 'done';

export default function CheckInPage() {
  const [step, setStep] = useState<Step>('identity');
  const [userName, setUserName] = useState('');
  const [email, setEmail] = useState('');
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [phonePhotoUrl, setPhonePhotoUrl] = useState<string | null>(null);
  const [umbrellaId, setUmbrellaId] = useState<string | null>(null);
  const [message, setMessage] = useState<string>('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>('');
  const fileInputRef = useRef<HTMLInputElement>(null);

  function pickAnotherPhoto() {
    setError('');
    setMessage('Pick a different photo. Tip: clean background, good lighting, umbrella fills most of the frame.');
    setPhonePhotoUrl(null);
    setStep('photo');
    // Clear the previous file so picking the same one re-fires onChange.
    if (fileInputRef.current) {
      fileInputRef.current.value = '';
      // open the picker right away on mobile so the user doesn't have to hunt
      // for the tiny "Choose File" control
      fileInputRef.current.click();
    }
  }

  async function startSession(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!userName.trim() || !email.trim()) {
      setError('Name and email are both required so we can alert you when the umbrella is moved.');
      return;
    }
    setBusy(true);
    setError('');
    try {
      const session = await api.createSession({ user_name: userName.trim(), email: email.trim() });
      setSessionId(session.id);
      setStep('photo');
      setMessage('Snap a close-up of your umbrella so the Pi camera can verify it.');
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
      setStep('register');
      setMessage('Photo saved. Tap "Register umbrella" to lock in protection.');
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
      setStep('done');
      setMessage(result.message);
      // Persist ownership claim so /umbrella/:id can show owner-only actions
      // even after navigation. Visitors without this localStorage entry get a
      // read-only view; backend also enforces via X-Session-Id header.
      try {
        localStorage.setItem(`grSession_${result.umbrella_id}`, sessionId);
      } catch {
        // localStorage disabled (private browsing, etc.) — owner can still act
        // by going through the in-page flow but won't survive reloads.
      }
    } catch (err) {
      const apiErr = err instanceof ApiError ? err : null;
      setError(apiErr?.message ?? (err instanceof Error ? err.message : 'Could not register umbrella'));
      // 400 = user-fixable (no umbrella detected, photo issue). Drop back to
      // the photo step so the file input re-enables and they can retry. Other
      // errors (503 vision down, 500) leave them on the register step so a
      // simple retry tap is enough.
      if (apiErr?.status === 400) {
        setPhonePhotoUrl(null);
        setStep('photo');
        setMessage('');
        if (fileInputRef.current) fileInputRef.current.value = '';
      }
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
          Scan the QR code, snap a photo, and place the umbrella in the monitored zone. We&apos;ll email
          you the moment someone touches it.
        </p>
        <p className="muted">
          GuardianRack doesn&apos;t physically prevent theft. We give you forensic evidence + a
          real-time alert so you can react before your umbrella leaves the area.
        </p>
      </section>

      <section className="card flow-card">
        <h2>Check-in flow</h2>
        {error ? <div className="error-box">{error}</div> : null}

        {step === 'identity' ? (
          <form onSubmit={startSession} className="stack">
            <label>
              Your name
              <input
                type="text"
                value={userName}
                onChange={(e) => setUserName(e.target.value)}
                placeholder="Bread"
                required
                disabled={busy}
              />
            </label>
            <label>
              Email
              <input
                type="email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="you@example.com"
                required
                disabled={busy}
              />
            </label>
            <p className="muted">
              We use your email only to send a single alert if your umbrella gets moved.
            </p>
            <button className="primary-button" type="submit" disabled={busy}>
              Protect my umbrella
            </button>
          </form>
        ) : null}

        {sessionId ? <p className="mono">session_id: {sessionId}</p> : null}

        {step === 'photo' || step === 'register' ? (
          <div className="upload-box">
            <strong>Step 2: snap a close-up of your umbrella.</strong>
            <p className="muted">
              We compare it against the Pi camera view to confirm ownership. Without a photo we can
              only see &quot;an umbrella&quot; in your zone — not yours specifically.
            </p>
            <input
              ref={fileInputRef}
              type="file"
              accept="image/*"
              capture="environment"
              onChange={uploadPhoto}
              disabled={busy || step === 'register'}
            />
          </div>
        ) : null}
        {phonePhotoUrl ? <img className="wide-preview" src={assetUrl(phonePhotoUrl)} alt="Phone upload preview" /> : null}

        {step === 'register' || step === 'done' ? (
          <>
            <StatusBadge status="Enhanced protection: phone + Pi multi-modal" tone="enhanced" />
            <button className="primary-button" onClick={register} disabled={busy || step === 'done'}>
              {step === 'done' ? 'Registered' : 'Register umbrella'}
            </button>
            {step === 'register' ? (
              <button
                className="secondary-button"
                type="button"
                onClick={pickAnotherPhoto}
                disabled={busy}
              >
                Pick a different photo
              </button>
            ) : null}
          </>
        ) : null}

        {step === 'photo' && error ? (
          <button
            className="secondary-button"
            type="button"
            onClick={pickAnotherPhoto}
            disabled={busy}
          >
            Try another photo
          </button>
        ) : null}

        {message ? <div className="info-box">{message}</div> : null}

        {umbrellaId ? (
          <div className="success-panel">
            <p className="mono">umbrella_id: {umbrellaId}</p>
            <Link className="primary-link" to={`/umbrella/${umbrellaId}`}>Open umbrella status</Link>
          </div>
        ) : null}
      </section>
    </main>
  );
}
