import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import "./index.css";
import Chat from "./pages/Chat";
import Explore from "./pages/Explore";
import Home from "./pages/Home";
import MyChats from "./pages/MyChats";
import Privacy from "./pages/Privacy";
import Approvals from "./pages/staff/Approvals";
import Calendar from "./pages/staff/Calendar";
import Connections from "./pages/staff/Connections";
import Company from "./pages/staff/Company";
import Data from "./pages/staff/Data";
import Followups from "./pages/staff/Followups";
import Handoffs from "./pages/staff/Handoffs";
import Leads from "./pages/staff/Leads";
import Listings from "./pages/staff/Listings";
import Overview from "./pages/staff/Overview";
import PrivacyRequests from "./pages/staff/Privacy";
import StaffShell from "./pages/staff/Shell";
import { ChoosePassword, CompanySignup } from "./pages/staff/StaffAuth";
import Team from "./pages/staff/Team";
import Visits from "./pages/staff/Visits";
import SignIn from "./pages/SignIn";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <BrowserRouter>
      <Routes>
        <Route path="/" element={<Home />} />
        <Route path="/explore" element={<Explore />} />
        <Route path="/signin" element={<SignIn />} />
        <Route path="/chats" element={<MyChats />} />
        <Route path="/privacy" element={<Privacy />} />
        <Route path="/c/:companyId" element={<Chat />} />
        <Route path="/chat/:siteKey" element={<Chat />} />
        <Route path="/staff/accept" element={<ChoosePassword kind="accept" />} />
        <Route path="/staff/signup" element={<CompanySignup />} />
        <Route path="/staff/reset" element={<ChoosePassword kind="reset" />} />
        <Route path="/staff" element={<StaffShell />}>
          <Route index element={<Overview />} />
          <Route path="approvals" element={<Approvals />} />
          <Route path="listings" element={<Listings />} />
          <Route path="company" element={<Company />} />
          <Route path="calendar" element={<Calendar />} />
          <Route path="integrations" element={<Connections />} />
          <Route path="leads" element={<Leads />} />
          <Route path="followups" element={<Followups />} />
          <Route path="handoffs" element={<Handoffs />} />
          <Route path="data" element={<Data />} />
          <Route path="visits" element={<Visits />} />
          <Route path="privacy" element={<PrivacyRequests />} />
          <Route path="team" element={<Team />} />
        </Route>
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </BrowserRouter>
  </StrictMode>,
);
