import { StrictMode, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, Navigate, Route, Routes, useLocation } from "react-router-dom";
import "./styles.css";
import { AuthProvider, useAuth } from "./lib/auth";
import type { Role } from "./lib/api";
import { Shell } from "./components/Layout";
import { Skeleton } from "./components/ui";
import Market from "./pages/Market";
import Login from "./pages/Login";
import Dashboard from "./pages/Dashboard";
import Owner from "./pages/Owner";
import SlaPage from "./pages/Sla";
import Admin from "./pages/Admin";
import Legal from "./pages/Legal";

function RequireRole({ roles, children }: { roles?: Role[]; children: ReactNode }) {
  const { user, loading } = useAuth();
  const loc = useLocation();
  if (loading) return <div className="content"><Skeleton /></div>;
  if (!user) return <Navigate to={`/login?next=${encodeURIComponent(loc.pathname)}`} replace />;
  if (roles && !roles.includes(user.role)) return <Navigate to="/dashboard" replace />;
  return <>{children}</>;
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <AuthProvider>
      <BrowserRouter>
        <Routes>
          <Route path="/login" element={<Login />} />
          <Route element={<Shell />}>
            <Route path="/" element={<Market />} />
            <Route path="/legal" element={<Legal />} />
            <Route path="/dashboard" element={<RequireRole><Dashboard /></RequireRole>} />
            <Route path="/sla" element={<RequireRole><SlaPage /></RequireRole>} />
            <Route path="/owner" element={<RequireRole roles={["owner", "admin"]}><Owner /></RequireRole>} />
            <Route path="/admin" element={<RequireRole roles={["admin"]}><Admin /></RequireRole>} />
            <Route path="*" element={<Navigate to="/" replace />} />
          </Route>
        </Routes>
      </BrowserRouter>
    </AuthProvider>
  </StrictMode>,
);
