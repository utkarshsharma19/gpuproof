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
import { ClusterList, ClusterPage } from "./pages/Clusters";
import { RentalPage, RentalsList } from "./pages/Rental";
import { DealPage, DealsList } from "./pages/Deals";
import { PoolList, PoolNew, PoolPage } from "./pages/Pools";
import Reports from "./pages/Reports";
import Advisor from "./pages/Advisor";
import Alerts from "./pages/Alerts";
import Landing from "./pages/Landing";
import { NotFound } from "./components/Layout";
import { useSearchParams } from "react-router-dom";

/** Visitors get the landing page; signed-in people and shared GPU links (?gpu=) go straight to the market. */
function Home() {
  const { user, loading } = useAuth();
  const [params] = useSearchParams();
  if (loading) return <div className="content"><Skeleton /></div>;
  return user || params.get("gpu") ? <Market /> : <Landing />;
}

function RequireRole({ roles, owner, children }: { roles?: Role[]; owner?: boolean; children: ReactNode }) {
  const { user, loading } = useAuth();
  const loc = useLocation();
  if (loading) return <div className="content"><Skeleton /></div>;
  if (!user) return <Navigate to={`/login?next=${encodeURIComponent(loc.pathname)}`} replace />;
  if (roles && !roles.includes(user.role)) return <Navigate to="/dashboard" replace />;
  if (owner && !user.owner_ref && user.role !== "admin") return <Navigate to="/dashboard" replace />;
  return <>{children}</>;
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <AuthProvider>
      <BrowserRouter>
        <Routes>
          <Route path="/login" element={<Login />} />
          <Route element={<Shell />}>
            <Route path="/" element={<Home />} />
            <Route path="/market" element={<Market />} />
            <Route path="/legal" element={<Legal />} />
            <Route path="/clusters" element={<ClusterList />} />
            <Route path="/clusters/:id" element={<ClusterPage />} />
            <Route path="/rentals" element={<RequireRole><RentalsList /></RequireRole>} />
            <Route path="/rentals/:id" element={<RequireRole><RentalPage /></RequireRole>} />
            <Route path="/reports" element={<Reports />} />
            <Route path="/advisor" element={<Advisor />} />
            <Route path="/alerts" element={<Alerts />} />
            <Route path="/pools" element={<PoolList />} />
            <Route path="/pools/new" element={<RequireRole owner><PoolNew /></RequireRole>} />
            <Route path="/pools/:id" element={<PoolPage />} />
            <Route path="/deals" element={<RequireRole><DealsList /></RequireRole>} />
            <Route path="/deals/:id" element={<RequireRole><DealPage /></RequireRole>} />
            <Route path="/dashboard" element={<RequireRole><Dashboard /></RequireRole>} />
            <Route path="/sla" element={<RequireRole><SlaPage /></RequireRole>} />
            <Route path="/owner" element={<RequireRole owner><Owner /></RequireRole>} />
            <Route path="/admin" element={<RequireRole roles={["admin"]}><Admin /></RequireRole>} />
            <Route path="*" element={<NotFound />} />
          </Route>
        </Routes>
      </BrowserRouter>
    </AuthProvider>
  </StrictMode>,
);
