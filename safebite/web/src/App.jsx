// The top of the app.
// If you're not logged in, it shows the login screen.
// If you are, it shows the three tabs: Scan, History, Profile.
//
// The login itself is a cookie only the browser and Flask can see, so all we
// keep here is who's logged in. Nothing secret is stored in the page.

import { useEffect, useState } from "react";
import { getMe, logout } from "./api";
import LoginScreen from "./screens/LoginScreen";
import ScanScreen from "./screens/ScanScreen";
import HistoryScreen from "./screens/HistoryScreen";
import ProfileScreen from "./screens/ProfileScreen";

const TABS = ["Scan", "History", "Profile"];

export default function App() {
  // undefined = still checking, null = logged out, otherwise the user
  const [user, setUser] = useState(undefined);
  const [tab, setTab] = useState("Scan");

  // when the page opens, ask Flask if our login cookie is still good
  useEffect(() => {
    getMe()
      .then((data) => setUser(data.user))
      .catch(() => setUser(null));
  }, []);

  function logIn(data, isNewAccount) {
    setUser(data.user);
    // new accounts go to Profile first to pick what they avoid
    setTab(isNewAccount ? "Profile" : "Scan");
  }

  async function logOut() {
    await logout().catch(() => {}); // Flask deletes the cookie
    setUser(null);
    setTab("Scan");
  }

  if (user === undefined) {
    return <p className="loading">Loading…</p>;
  }
  if (user === null) {
    return <LoginScreen onLogIn={logIn} />;
  }

  return (
    <div className="app">
      <main>
        {tab === "Scan" && <ScanScreen goToProfile={() => setTab("Profile")} />}
        {tab === "History" && <HistoryScreen />}
        {tab === "Profile" && <ProfileScreen user={user} onLogOut={logOut} />}
      </main>

      <nav className="tabs">
        {TABS.map((name) => (
          <button key={name} className={tab === name ? "tab active" : "tab"} onClick={() => setTab(name)}>
            {name}
          </button>
        ))}
      </nav>
    </div>
  );
}
