import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import "./index.css";
import Chat from "./pages/Chat";
import Home from "./pages/Home";
import Approvals from "./pages/staff/Approvals";
import Data from "./pages/staff/Data";
import Handoffs from "./pages/staff/Handoffs";
import Leads from "./pages/staff/Leads";
import Safety from "./pages/staff/Safety";
import StaffShell from "./pages/staff/Shell";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <BrowserRouter>
      <Routes>
        <Route path="/" element={<Home />} />
        <Route path="/chat/:siteKey" element={<Chat />} />
        <Route path="/staff" element={<StaffShell />}>
          <Route index element={<Approvals />} />
          <Route path="leads" element={<Leads />} />
          <Route path="handoffs" element={<Handoffs />} />
          <Route path="data" element={<Data />} />
          <Route path="safety" element={<Safety />} />
        </Route>
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </BrowserRouter>
  </StrictMode>,
);
