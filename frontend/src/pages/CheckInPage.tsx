import { ChangeEvent, useRef, useState, useEffect } from 'react';
import { Link } from 'react-router-dom';
import { api, ApiError, assetUrl } from '../api';
import StatusBadge from '../components/StatusBadge';

type Step = 'identity' | 'photo' | 'register' | 'done';

export default function CheckInPage() {
  const [step, setStep] = useState<Step>('identity');
  const [userName, setUserName] = useState('');
  const [email, setEmail] = useState('');
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [phonePhotoUrl, setPhonePhotoUrl] = useState<string | null>(null);
  const [localPreviewUrl, setLocalPreviewUrl] = useState<string | null>(null);
  const [uploadProgress, setUploadProgress] = useState<number | null>(null);
  const [umbrellaId, setUmbrellaId] = useState<string | null>(null);
  const [message, setMessage] = useState<string>('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>('');
  const fileInputRef = useRef<HTMLInputElement>(null);

  // lookup (view umbrella) states
  const [lookupEmail, setLookupEmail] = useState('');
  const [lookupResults, setLookupResults] = useState<any[]>([]);
  const [lookupBusy, setLookupBusy] = useState(false);
  const [lookupError, setLookupError] = useState<string>('');

  // Load saved identity from localStorage on mount
  useEffect(() => {
    try {
      const savedName = localStorage.getItem('gr_user_name');
      const savedEmail = localStorage.getItem('gr_email');
      if (savedName) setUserName(savedName);
      if (savedEmail) setEmail(savedEmail);
    } catch {
      /* ignore storage errors */
    }
  }, []);

  // Keep localStorage in sync when user edits fields
  useEffect(() => {
    try {
      if (userName) localStorage.setItem('gr_user_name', userName);
      else localStorage.removeItem('gr_user_name');
    } catch {}
  }, [userName]);

  useEffect(() => {
    try {
      if (email) localStorage.setItem('gr_email', email);
      else localStorage.removeItem('gr_email');
    } catch {}
  }, [email]);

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

  // Upload with progress using XHR (so we can show percentage)
  function uploadWithProgress(sessionId: string, file: File) {
    return new Promise<any>((resolve, reject) => {
      const url = `/api/sessions/${sessionId}/photo`;
      const fd = new FormData();
      fd.append('photo', file);

      const xhr = new XMLHttpRequest();
      xhr.open('POST', url, true);
      xhr.upload.onprogress = (ev) => {
        if (ev.lengthComputable) {
          setUploadProgress(Math.round((ev.loaded / ev.total) * 100));
        }
      };
      xhr.onload = () => {
        setUploadProgress(100);
        if (xhr.status >= 200 && xhr.status < 300) {
          try {
            const json = JSON.parse(xhr.responseText);
            resolve(json);
          } catch (e) {
            resolve({}); // fallback
          }
        } else {
          reject(new Error(`Upload failed (${xhr.status})`));
        }
      };
      xhr.onerror = () => reject(new Error('Network error during upload'));
      xhr.send(fd);
    });
  }

  async function startSession(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!userName.trim() || !email.trim()) {
      setError('Name and email are both required so we can alert you when the umbrella is moved.');
      return;
    }
    if (!selectedFile) {
      setError('Please choose a photo of your umbrella.');
      return;
    }
    setBusy(true);
    setError('');
    try {
      // 1) create session
      const session = await api.createSession({ user_name: userName.trim(), email: email.trim() });
      setSessionId(session.id);
      setMessage('Uploading photo and registering umbrella...');
      // Persist identity for future visits
      try {
        localStorage.setItem('gr_user_name', userName.trim());
        localStorage.setItem('gr_email', email.trim());
      } catch {}

      // 2) upload photo
      const uploadRes = await api.uploadPhoto(session.id, selectedFile as File);
      setPhonePhotoUrl(uploadRes.phone_photo_url);

      // 3) register with vision service (restore full backend check)
      const reg = await api.registerUmbrella(session.id);
      // reg has umbrella_id (no `id` property), so prefer umbrella_id directly
      setUmbrellaId(reg.umbrella_id ?? null);
      setStep('done');
      setMessage(reg.message ?? 'Registered successfully.');
      try {
        if (reg?.umbrella_id) {
          localStorage.setItem(`grSession_${reg.umbrella_id}`, session.id);
        }
      } catch {}
    } catch (err) {
      const apiErr = err instanceof ApiError ? err : null;
      setError(apiErr?.message ?? (err instanceof Error ? err.message : 'Could not complete registration'));
      // if user-fixable (no umbrella detected) allow retry by clearing photo
      if (apiErr?.status === 400) {
        setSelectedFile(null);
        setPhonePhotoUrl(null);
        setStep('identity');
        if (fileInputRef.current) fileInputRef.current.value = '';
      }
    } finally {
      setBusy(false);
    }
  }

  // handle file selection locally (preview + keep for submit)
  function onFileSelected(e: ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0] ?? null;
    // revoke previous preview if present
    if (localPreviewUrl) {
      try { URL.revokeObjectURL(localPreviewUrl); } catch {}
      setLocalPreviewUrl(null);
    }
    if (file) {
      setSelectedFile(file);
      try {
        const url = URL.createObjectURL(file);
        setLocalPreviewUrl(url);
      } catch {}
    } else {
      setSelectedFile(null);
      setLocalPreviewUrl(null);
    }
  }

  // cleanup object URL on unmount
  useEffect(() => {
    return () => {
      if (localPreviewUrl) {
        try { URL.revokeObjectURL(localPreviewUrl); } catch {}
      }
    };
  }, [localPreviewUrl]);

  // only produce a usable preview src when there is a real URL
  const previewSrc = phonePhotoUrl ? assetUrl(phonePhotoUrl) : (localPreviewUrl ?? null);

  function protectAnother() {
    // 直接重新整理頁面，回到最初的 check-in 狀態
    try {
      window.location.reload();
    } catch {
      // fallback: 導回首頁
      window.location.href = '/';
    }
  }

  async function viewUmbrellasByEmail(): Promise<void> {
    const email = lookupEmail.trim();
    setLookupError('');
    setLookupResults([]);
    if (!email) {
      setLookupError('Please enter an email address to search.');
      return;
    }
    setLookupBusy(true);
    try {
      // Prefer an api helper if present; otherwise fall back to a simple fetch.
      let results: any[] = [];
      if (typeof (api as any).lookupUmbrellasByEmail === 'function') {
        results = await (api as any).lookupUmbrellasByEmail(email);
      } else {
        const res = await fetch(`/api/umbrellas?email=${encodeURIComponent(email)}`);
        if (!res.ok) {
          const body = await res.json().catch(() => null);
          throw new Error(body?.message ?? `Lookup failed (${res.status})`);
        }
        results = await res.json();
      }

      if (!Array.isArray(results)) results = results ? [results] : [];
      setLookupResults(results);
      if (!results.length) setLookupError('No umbrellas found for that email.');
    } catch (err) {
      const apiErr = err instanceof ApiError ? err : null;
      setLookupError(apiErr?.message ?? (err instanceof Error ? err.message : 'Lookup failed'));
    } finally {
      setLookupBusy(false);
    }
  }
  return (
    <main className="hero-grid">
      <style>{`
        /* hide top-right dashboard / checkin links (page-scoped) */
        a[href="/dashboard"], a[href="/checkin"],
        .top-nav a[href="/dashboard"], .top-nav a[href="/checkin"] {
          display: none !important;
        }
        /* warning icon */
        .warning-icon { display:inline-flex; width:20px; height:20px; margin-right:8px; vertical-align:middle; color:#f59e0b; }
        .warning-icon svg { width:100%; height:100%; fill:currentColor; }
        /* top-left brand */
        .top-left { position: absolute; top: 12px; left: 12px; z-index:50; }
        .top-left .brand { font-weight: 700; text-decoration: none; color: inherit; font-size: 1rem; }

        /* avoid rendering empty boxes inside the flow card (prevents stray blank element) */
        .flow-card > div:empty,
        .flow-card p:empty,
        .flow-card .mono:empty {
          display: none !important;
          margin: 0 !important;
          padding: 0 !important;
          border: none !important;
          height: auto !important;
        }
        /* ensure hr is a thin rule, not a block box */
        .flow-card hr { border: 0; border-top: 1px solid #eee; margin: 16px 0; }
      `}</style>

      <section className="hero-card">
        <h1>Protect an unattended umbrella in under a minute.</h1>
        <p className="lead">
           Scan the QR code, snap a photo, and place the umbrella in the monitored zone. We&apos;ll email
           you the moment someone touches it.
         </p>
        <p className="lead">
          <span className="warning-icon" aria-hidden>
            <svg viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg" aria-hidden="true" focusable="false">
              <path d="M1 21h22L12 2 1 21zM13 16h-2v-2h2v2zm0-4h-2v-4h2v4z"/>
            </svg>
          </span>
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
            <label>
              Photo of your umbrella
              <input
                ref={fileInputRef}
                type="file"
                accept="image/*"
                onChange={onFileSelected}
                required
                disabled={busy}
              />
            </label>
            <button className="primary-button" type="submit" disabled={busy}>
              Protect my umbrella
            </button>
          </form>
        ) : null}

        {sessionId ? <p className="mono">session_id: {sessionId}</p> : null}

        {/* single preview image — only render when previewSrc is non-null */}
        {previewSrc ? (
          <div style={{marginTop:12}}>
            {uploadProgress !== null && uploadProgress < 100 ? (
              <div className="muted" style={{fontSize:'0.85rem', marginBottom:6}}>Uploading... {uploadProgress}%</div>
            ) : null}
            <img
              className="wide-preview"
              src={previewSrc}
              alt={phonePhotoUrl ? "Phone uploaded photo" : "Phone local preview"}
            />
          </div>
        ) : null}

        {step === 'done' ? (
          <>
            <div style={{marginTop:8, display: 'flex', gap: 8, alignItems: 'center'}}>
              <button className="secondary-button" type="button" onClick={protectAnother}>Protect another</button>
              {umbrellaId ? (
                <Link className="primary-link" to={`/umbrella/${umbrellaId}`}>View umbrella</Link>
              ) : null}
            </div>
          </>
        ) : null}

        {message ? <div className="info-box">{message}</div> : null}

        {umbrellaId ? (
          <div className="success-panel">
            <p className="mono">umbrella_id: {umbrellaId}</p>
            <Link className="primary-link" to={`/umbrella/${umbrellaId}`}>Open umbrella status</Link>
          </div>
        ) : null}

        {/* View my protected umbrella (同一 card，置於 check-in 下方，功能獨立) */}
        <hr style={{margin:'16px 0', borderColor:'#eee'}} />
        <h3 style={{marginTop:0}}>View my protected umbrella</h3>
        <div style={{marginBottom:12}}>
          <div className="inline-form" style={{display:'flex', gap:8, alignItems:'center'}}>
            <input
              type="email"
              placeholder="Enter email to view registered umbrellas"
              value={lookupEmail}
              onChange={(e) => setLookupEmail(e.target.value)}
              disabled={lookupBusy}
              style={{flex:1}}
              aria-label="Email to lookup umbrellas"
            />
            <button
              type="button"
              className="secondary-button"
              onClick={() => viewUmbrellasByEmail()}
              disabled={lookupBusy || !lookupEmail.trim()}
            >
              {lookupBusy ? 'Searching…' : 'View umbrella'}
            </button>
          </div>
          {lookupError ? <div className="muted" style={{color:'#b71c1c', marginTop:8}}>{lookupError}</div> : null}
          {lookupResults.length ? (
            <ul style={{marginTop:8}}>
              {lookupResults.map((u) => (
                <li key={u.id || (u.umbrella_id ?? Math.random())}>
                  <Link to={`/umbrella/${u.id ?? u.umbrella_id}`}>umbrella: {u.id ?? u.umbrella_id}</Link>
                  {u.status ? <span className="muted" style={{marginLeft:8}}>({u.status})</span> : null}
                </li>
              ))}
            </ul>
          ) : null}
        </div>
      </section>
    </main>
  );
}
