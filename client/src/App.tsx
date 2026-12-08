import { Toaster } from "@/components/ui/toaster";
import { Toaster as Sonner } from "@/components/ui/sonner";
import { TooltipProvider } from "@/components/ui/tooltip";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  BrowserRouter,
  Navigate,
  Routes,
  Route,
  useLocation,
  useNavigate,
} from "react-router-dom";
import { useEffect } from "react";
import Workflow from "./pages/Workflow";
import WorkflowExecution from "./pages/WorkflowExecution";
import NotFound from "./pages/NotFound";
import SignUp from "./pages/SignUp";
import SignIn from "./pages/SignIn";
import ScriptEditor from "./pages/ScriptEditor";
import ScriptViewer from "./pages/ScriptViewer";
import Landing from "./pages/Landing";
import { LoadingProvider } from "./contexts/loading/loading-context";
import Dashboard from "./pages/Dashboard";
import ProtectedRoute from "./components/auth/ProtectedRoute";
import "./App.css";
import { ThemeProvider } from "./contexts/theme/theme-context";
import AutobotChat from "./pages/AutobotChat";
import AutobotDashboard from "./pages/AutobotDashboard";
import AutobotArchived from "./pages/AutobotArchived";
import Workflows from "./pages/Workflows";
import Library from "./pages/Library";
import Settings from "./pages/Settings";
import Profile from "./pages/Profile";
import Plans from "./pages/Plans";
import Billing from "./pages/Billing";
import { SSOCallback } from "./components/auth/SSOCallback";
import { ClerkProvider } from "@clerk/clerk-react";
import PublicRoute from "./components/auth/PublicRoute";
import LimitExceed from "./pages/LimitExceed";
import ExecutionLogs from "./pages/ExecutionLogs";
import AccountReactivationRequest from "./pages/AccountReactivationRequest";
import ReportBug from "./pages/ReportBug";
import CliAuth from "./pages/CliAuth";
import FaqContact from "./pages/FaqContact";
import SignOut from "./pages/SignOut";
import Terms from "./pages/Terms";
import Privacy from "./pages/Privacy";
import RouteSEO from "./components/seo/RouteSEO";
import ScrollManager from "./components/ScrollManager";
import { pathOf, rememberLastPath, withRedirect } from "./lib/redirect";

const queryClient = new QueryClient();

const ERROR_ROUTES = new Set(["/server-error", "/limit-exceeded"]);

const ServerErrorListener = () => {
  const navigate = useNavigate();

  useEffect(() => {
    // Send the user to the error page with `redirect_url` = the page they were
    // on, so "Try again" (or a refresh) returns them there. If we're already
    // on an error page, keep its original redirect instead of overwriting it.
    const goToError = (errorPath: string) => {
      if (ERROR_ROUTES.has(window.location.pathname)) return;
      navigate(withRedirect(errorPath, pathOf(window.location)));
    };

    const handleServerError = () => {
      goToError("/server-error");
    };

    const handleLimitExceeded = () => {
      goToError("/limit-exceeded");
    };

    window.addEventListener("server-error", handleServerError);
    window.addEventListener("limit-exceeded", handleLimitExceeded);
    return () => {
      window.removeEventListener("server-error", handleServerError);
      window.removeEventListener("limit-exceeded", handleLimitExceeded);
    };
  }, [navigate]);

  return null;
};

// Remembers the last page visited in this tab so /signout can send the user
// back there after they sign in again (auth/error routes are ignored).
const LastLocationTracker = () => {
  const location = useLocation();

  useEffect(() => {
    rememberLastPath(pathOf(location));
  }, [location]);

  return null;
};

// The dashboard moved when it gained SageCode usage; keep old bookmarks (and
// any ?tab=) working.
const LegacyAgentDashboardRedirect = () => {
  const { search } = useLocation();
  return <Navigate to={{ pathname: "/agent/dashboard", search }} replace />;
};

// Autobot moved from /ai/autobot to /agent/autobot (next to the Agent
// Dashboard). Keeps the rest of the path (/archived, /<thread id>) and query.
const LegacyAutobotRedirect = () => {
  const { pathname, search } = useLocation();
  const rest = pathname.replace(/^\/ai\/autobot/, "");
  return <Navigate to={{ pathname: `/agent/autobot${rest}`, search }} replace />;
};

const App = () => {
  const PUBLISHABLE_KEY = import.meta.env.VITE_CLERK_PUBLISHABLE_KEY;

  if (!PUBLISHABLE_KEY) {
    throw new Error("Missing Publishable Key");
  }

  return (
    <ClerkProvider publishableKey={PUBLISHABLE_KEY}>
      <QueryClientProvider client={queryClient}>
        <ThemeProvider>
          <LoadingProvider>
            <TooltipProvider>
              <Toaster />
              <Sonner />
              <BrowserRouter>
                <ServerErrorListener />
                <LastLocationTracker />
                <ScrollManager />
                <RouteSEO />
                <Routes>
                  {/* Protected Routes */}
                  <Route element={<ProtectedRoute />}>
                    <Route path="/workflow/new" element={<Workflow />} />
                    <Route path="/workflow/:id" element={<Workflow />} />
                    <Route
                      path="/workflow/execution/:id"
                      element={<WorkflowExecution />}
                    />
                    <Route path="/workflows" element={<Workflows />} />
                    <Route path="/library" element={<Library />} />
                    <Route path="/dashboard" element={<Dashboard />} />
                    <Route path="/script-editor" element={<ScriptEditor />} />
                    <Route
                      path="/script-editor/:name"
                      element={<ScriptEditor />}
                    />
                    <Route path="/raw/:id" element={<ScriptViewer />} />
                    <Route path="/execution-logs" element={<ExecutionLogs />} />
                    {/* Autobot and its dashboard live under /agent/. */}
                    <Route path="/agent/autobot" element={<AutobotChat />} />
                    <Route
                      path="/agent/autobot/archived"
                      element={<AutobotArchived />}
                    />
                    <Route path="/agent/autobot/:id" element={<AutobotChat />} />
                    {/* Usage for Autobot (web) and SageCode (terminal). */}
                    <Route
                      path="/agent/dashboard"
                      element={<AutobotDashboard />}
                    />
                    {/* Old /ai/autobot addresses (bookmarks, remembered
                        last page) redirect to their new homes. */}
                    <Route
                      path="/ai/autobot/dashboard"
                      element={<LegacyAgentDashboardRedirect />}
                    />
                    <Route path="/ai/autobot/*" element={<LegacyAutobotRedirect />} />
                    <Route path="/ai/autobot" element={<LegacyAutobotRedirect />} />
                    <Route path="/settings" element={<Settings />} />
                    <Route path="/profile" element={<Profile />} />
                    <Route path="/plans" element={<Plans />} />
                    <Route path="/billing" element={<Billing />} />
                    <Route
                      path="/account-activation-request"
                      element={<AccountReactivationRequest />}
                    />
                    <Route path="/report-bug" element={<ReportBug />} />
                    {/* Approve a `sagex auth login` (SageCode CLI sign-in) */}
                    <Route path="/cli-auth" element={<CliAuth />} />
                  </Route>

                  {/* Public Routes - redirect to dashboard if authenticated */}
                  <Route element={<PublicRoute />}>
                    <Route path="/signup" element={<SignUp />} />
                    <Route path="/signin" element={<SignIn />} />
                    <Route path="/" element={<Landing />} />
                  </Route>

                  {/* SSO Callback - no redirect needed */}
                  <Route path="/sso-callback" element={<SSOCallback />} />

                  {/* Open to everyone, signed in or not (no auth redirect) */}
                  <Route path="/faq" element={<FaqContact />} />
                  {/* Contact form lives on the FAQ page */}
                  <Route
                    path="/contact"
                    element={<Navigate to="/faq#contact" replace />}
                  />
                  <Route path="/terms" element={<Terms />} />
                  <Route path="/privacy" element={<Privacy />} />
                  <Route path="/signout" element={<SignOut />} />

                  {/* Server Error Route */}
                  <Route
                    path="/server-error"
                    element={
                      <NotFound
                        header="Server Issue"
                        userMessage="Our servers are currently experiencing difficulties or are down for maintenance. Please try again in a few moments."
                        errorCode="500"
                      />
                    }
                  />
                  <Route
                    path="/limit-exceeded"
                    element={
                      <LimitExceed
                        header="Limit Exceeded"
                        userMessage="Too many requests. Please try again later."
                        errorCode="429"
                      />
                    }
                  />

                  {/* Catch-all Route */}
                  <Route path="*" element={<NotFound />} />
                </Routes>
              </BrowserRouter>
            </TooltipProvider>
          </LoadingProvider>
        </ThemeProvider>
      </QueryClientProvider>
    </ClerkProvider>
  );
};

export default App;
