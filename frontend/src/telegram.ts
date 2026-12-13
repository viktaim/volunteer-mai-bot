export interface TelegramUser {
    id: number;
    username?: string;
    first_name: string;
    last_name?: string;
    photo_url?: string;
}

interface TelegramWebApp {
    ready: () => void;
    expand: () => void;
    close: () => void;
    initData: string;
    initDataUnsafe: {
        user?: TelegramUser;
    };
}

const INIT_DATA_STORAGE_KEY = "telegram-mini-app-init-data";
let cachedInitData: string | undefined;

declare global {
    interface Window {
        Telegram?: {
            WebApp: TelegramWebApp;
        };
    }
}

export function getTelegramInitData(): string | undefined {
    const sdkInitData = window.Telegram?.WebApp?.initData;
    if (sdkInitData) return sdkInitData;
    if (cachedInitData) return cachedInitData;

    try {
        return window.sessionStorage.getItem(INIT_DATA_STORAGE_KEY) || undefined;
    } catch (error) {
        console.error("Could not read cached Telegram Mini App initData.", error);
        return undefined;
    }
}

export function initializeTelegramLaunchData(): void {
    const launchParams = new URLSearchParams(window.location.hash.slice(1));
    const initData = window.Telegram?.WebApp?.initData
        || launchParams.get("tgWebAppData")
        || undefined;

    if (initData) {
        cachedInitData = initData;
        try {
            window.sessionStorage.setItem(INIT_DATA_STORAGE_KEY, initData);
        } catch (error) {
            console.error("Could not cache Telegram Mini App initData.", error);
        }
    }

    if (launchParams.has("tgWebAppData")) {
        window.history.replaceState(
            window.history.state,
            "",
            `${window.location.pathname}${window.location.search}#/`,
        );
    }
}

export function getTelegramUser(): TelegramUser | undefined {
    const tg = window.Telegram?.WebApp;

    if (tg?.initDataUnsafe?.user) {
        return tg.initDataUnsafe.user;
    }

    const initData = getTelegramInitData();
    if (!initData) return undefined;

    try {
        const userValue = new URLSearchParams(initData).get("user");
        if (!userValue) return undefined;
        const user = JSON.parse(userValue) as Partial<TelegramUser>;
        if (
            typeof user.id !== "number"
            || !Number.isInteger(user.id)
            || typeof user.first_name !== "string"
        ) {
            return undefined;
        }
        return user as TelegramUser;
    } catch {
        return undefined;
    }
}

export async function apiRequest<T>(
    path: string,
    options: RequestInit = {},
): Promise<T> {
    const initData = getTelegramInitData();
    if (!initData) {
        throw new Error("Откройте приложение через Telegram.");
    }

    const headers = new Headers(options.headers);
    headers.set("Authorization", `tma ${initData}`);

    const response = await fetch(`/api/v1${path}`, { ...options, headers });
    if (!response.ok) {
        const detail = await response.text();
        throw new Error(detail || `Ошибка API: ${response.status}`);
    }

    return response.json() as Promise<T>;
}
