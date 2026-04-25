import { Link, Navigate, Route, Routes } from 'react-router-dom';
import CheckInPage from './pages/CheckInPage';
import UmbrellaStatusPage from './pages/UmbrellaStatusPage';
import DashboardPage from './pages/DashboardPage';

export default function App() {
  return (
    <div className="app-shell">
      <nav className="top-nav">
        <Link className="brand" to="/checkin">GuardianRack</Link>
        <div className="nav-links">
          <Link to="/checkin">Check in</Link>
          <Link to="/dashboard">Dashboard</Link>
        </div>
      </nav>
      <Routes>
        <Route path="/" element={<Navigate to="/checkin" replace />} />
        <Route path="/checkin" element={<CheckInPage />} />
        <Route path="/umbrella/:id" element={<UmbrellaStatusPage />} />
        <Route path="/dashboard" element={<DashboardPage />} />
      </Routes>
    </div>
  );
}

