import { useEffect, useState } from "react";

import EventNode from "../components/EventNode";
import ProfileNode from "../components/ProfileNode";
import { apiRequest, type TelegramUser } from "../telegram";

interface EventData {
    event_id: number;
    date: string;
    title: string;
    description: string;
    registered: boolean;
}

export default function HomePage({ user }: { user?: TelegramUser }) {
    const [eventsResult, setEventsResult] = useState<{
        userId: number;
        events: EventData[];
    } | null>(null);
    const [requestError, setRequestError] = useState<{
        userId: number;
        message: string;
    } | null>(null);
    const userId = user?.id;

    useEffect(() => {
        if (userId === undefined) return;

        const controller = new AbortController();
        apiRequest<EventData[]>("/events", { signal: controller.signal })
            .then((events) => setEventsResult({
                userId,
                events: events.filter((event) => event.registered),
            }))
            .catch((error: unknown) => {
                if (controller.signal.aborted) return;
                console.error(error);
                setRequestError({
                    userId,
                    message: error instanceof Error
                        ? error.message
                        : "Не удалось загрузить мероприятия.",
                });
            });

        return () => controller.abort();
    }, [userId]);

    const error = userId === undefined
        ? "Откройте приложение через Telegram."
        : requestError?.userId === userId
            ? requestError.message
            : null;
    const data = userId === undefined
        ? []
        : eventsResult?.userId === userId
            ? eventsResult.events
            : null;

    return (
        <div className="flex flex-col items-start gap-6">
            <h1 className="text-xl text-white">Ваш профиль</h1>

            <ProfileNode user={user} />

            <div className="w-full">
                <h1 className="mb-2 text-xl text-white">
                    Ближайшие мероприятия
                </h1>

                {error ? (
                    <p className="text-white">{error}</p>
                ) : data === null ? (
                    <p className="text-white">Загрузка...</p>
                ) : data.length ? (
                    data.map((event) => (
                        <EventNode
                            key={event.event_id}
                            date={event.date}
                            title={event.title}
                            description={event.description}
                        />
                    ))
                ) : (
                    <p className="text-white">Вы пока не записаны на мероприятия.</p>
                )}
            </div>
        </div>
    );
}