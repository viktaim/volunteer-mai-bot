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
    const [events, setEvents] = useState<EventData[] | null>(null);
    const [requestError, setRequestError] = useState<string | null>(null);

    useEffect(() => {
        const controller = new AbortController();
        apiRequest<EventData[]>("/events", { signal: controller.signal })
            .then((result) => {
                setEvents(result.filter((event) => event.registered));
            })
            .catch((error: unknown) => {
                if (controller.signal.aborted) return;
                console.error(error);
                setRequestError(error instanceof Error
                    ? error.message
                    : "Не удалось загрузить мероприятия.");
            });

        return () => controller.abort();
    }, []);

    return (
        <div className="flex flex-col items-start gap-6">
            <h1 className="text-xl text-white">Ваш профиль validate</h1>

            <ProfileNode user={user} />

            <div className="w-full">
                <h1 className="mb-2 text-xl text-white">
                    Ближайшие мероприятия
                </h1>

                {requestError ? (
                    <p className="text-white">{requestError}</p>
                ) : events === null ? (
                    <p className="text-white">Загрузка...</p>
                ) : events.length ? (
                    events.map((event) => (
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