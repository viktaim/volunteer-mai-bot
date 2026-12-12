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

export function getTelegramUser(): TelegramUser | undefined {
    const tg = window.Telegram?.WebApp;
    if (!tg) return undefined;

    if (tg.initDataUnsafe?.user) {
        return tg.initDataUnsafe.user;
    }

    if (!tg.initData) return undefined;

    try {
        const userValue = new URLSearchParams(tg.initData).get("user");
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
    const initData = window.Telegram?.WebApp?.initData;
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
