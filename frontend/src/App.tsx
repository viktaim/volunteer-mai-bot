
import { useEffect, useState } from "react";
import { HashRouter, Routes, Route } from "react-router-dom";

import HomePage from "./pages/HomePage";
import { BottomMenu } from "./components/BottomMenu";
import RatingPage from "./pages/RatingPage";
import GamePage from "./pages/GamePage";
import SettingsPage from "./pages/SettingsPage";
import AdminPage from "./pages/AdminPage";
import { getTelegramUser } from "./telegram";

export default function App() {
    const tg = window.Telegram?.WebApp;
    const [user, setUser] = useState(getTelegramUser);

    useEffect(() => {
        tg?.ready();
        tg?.expand();

        if (!user) {
            const interval = window.setInterval(() => {
                const telegramUser = getTelegramUser();
                if (telegramUser) {
                    setUser(telegramUser);
                }
            }, 100);
            return () => window.clearInterval(interval);
        }
    }, [tg, user]);

    return (
        <HashRouter>
            <main className="min-h-svh w-full bg-prim font-rubik">
                <div className="mx-auto flex min-h-svh w-full max-w-md flex-col px-8 pt-8">
                    <div className="flex-1">
                        <Routes>
                            <Route path="/" element={<HomePage user={user} />} />
                            <Route path="/game" element={<GamePage />} />
                            <Route path="/rating" element={<RatingPage />} />
                            <Route path="/settings" element={<SettingsPage />} />
                            <Route path="/admin" element={<AdminPage />} />
                        </Routes>
                    </div>

                    <div className="sticky bottom-0 z-50 pt-6 pb-[max(1.5rem,env(safe-area-inset-bottom))]">
                        <BottomMenu />
                    </div>
                </div>
            </main>
        </HashRouter>
    );
}
