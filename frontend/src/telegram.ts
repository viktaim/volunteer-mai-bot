import {
    LaunchParamsRetrieveError,
    retrieveRawInitData,
} from "@tma.js/bridge";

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

    try {
        return retrieveRawInitData();
    } catch (error) {
        if (error instanceof LaunchParamsRetrieveError) return undefined;
        throw error;
    }
}

export function initializeTelegramLaunchData(): void {
    const launchParams = new URLSearchParams(window.location.hash.slice(1));
    getTelegramInitData();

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
        throw new Error(
            "Telegram Web App не передал данные авторизации (initData).",
        );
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
