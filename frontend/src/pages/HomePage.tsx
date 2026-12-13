import { useEffect, useState } from "react";
import { Link } from "react-router-dom";

import EventNode from "../components/EventNode";
import ProfileNode from "../components/ProfileNode";
import Skeleton from "../components/Skeleton";
import { apiRequest, type TelegramUser } from "../telegram";

interface EventData {
    event_id: number;
    date: string;
    title: string;
    description: string;
    registered: boolean;
    registered_count: number;
    capacity: number | null;
}

interface DashboardData {
    is_admin: boolean;
    profile: {
        username: string | null;
        first_name: string;
        score: number;
        rating_rank: number;
    };
    hours: {
        approved_hours: number;
        pending_hours: number;
    };
}

export default function HomePage({ user }: { user?: TelegramUser }) {
    const [events, setEvents] = useState<EventData[] | null>(null);
    const [dashboard, setDashboard] = useState<DashboardData | null>(null);
    const [requestError, setRequestError] = useState<string | null>(null);
    const [actionError, setActionError] = useState<string | null>(null);
    const [pendingEventId, setPendingEventId] = useState<number | null>(null);

    useEffect(() => {
        const controller = new AbortController();
        Promise.all([
            apiRequest<DashboardData>("/me/dashboard", { signal: controller.signal }),
            apiRequest<EventData[]>("/events", { signal: controller.signal }),
        ])
            .then(([dashboardData, eventData]) => {
                setDashboard(dashboardData);
                setEvents(eventData);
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

    async function toggleRegistration(event: EventData) {
        setPendingEventId(event.event_id);
        setActionError(null);
        try {
            const registered = !event.registered;
            await apiRequest<{ registered: boolean }>(
                `/events/${event.event_id}/registrations`,
                registered
                    ? {
                        method: "POST",
                        headers: { "Content-Type": "application/json" },
                        body: "{}",
                    }
                    : { method: "DELETE" },
            );
            setEvents((current) => current?.map((item) => item.event_id === event.event_id
                ? {
                    ...item,
                    registered,
                    registered_count: Math.max(
                        0,
                        item.registered_count + (registered ? 1 : -1),
                    ),
                }
                : item) ?? null);
        } catch (error) {
            console.error(error);
            setActionError(error instanceof Error
                ? error.message
                : "Не удалось изменить запись на мероприятие.");
        } finally {
            setPendingEventId(null);
        }
    }

    const profileUser = {
        ...user,
        first_name: dashboard?.profile.first_name ?? user?.first_name,
        username: dashboard?.profile.username ?? user?.username,
    };

    return (
        <div className="flex flex-col items-start gap-6">
            <h1 className="text-xl text-white">Ваш профиль</h1>

            {dashboard === null && !requestError ? (
                <div className="flex w-full items-center gap-3 rounded-4xl bg-sec p-4">
                    <Skeleton className="size-12 shrink-0 rounded-full" />
                    <Skeleton className="h-5 w-36" />
                    <Skeleton className="ml-auto size-10 rounded-xl" />
                </div>
            ) : (
                <ProfileNode user={profileUser} />
            )}

            {dashboard ? (
                <div className="flex w-full flex-col gap-3 text-white">
                    <section className="flex min-w-0 items-center justify-between gap-4 rounded-2xl bg-sec p-4">
                        <div>
                            <p className="text-sm text-white/70">Рейтинг</p>
                            <p className="mt-1 text-sm text-white/70">
                                место #{dashboard.profile.rating_rank}
                            </p>
                        </div>
                        <p className="text-2xl font-medium tabular-nums">
                            {dashboard.profile.score} баллов
                        </p>
                    </section>
                    <section className="min-w-0 rounded-2xl bg-sec p-4">
                        <h2 className="text-sm text-white/70">Часы волонтёрства</h2>
                        <div className="mt-3 grid grid-cols-2 gap-3">
                            <div className="min-w-0 rounded-xl bg-black/10 p-3">
                                <p className="text-2xl font-medium tabular-nums">
                                    {dashboard.hours.approved_hours}
                                </p>
                                <p className="mt-1 text-xs text-white/70">подтверждено</p>
                            </div>
                            <div className="min-w-0 rounded-xl bg-black/10 p-3">
                                <p className="text-2xl font-medium tabular-nums">
                                    {dashboard.hours.pending_hours}
                                </p>
                                <p className="mt-1 text-xs text-white/70">на проверке</p>
                            </div>
                        </div>
                    </section>
                </div>
            ) : !requestError ? (
                <div className="flex w-full flex-col gap-3">
                    <div className="rounded-2xl bg-sec p-4">
                        <div className="flex items-center justify-between">
                            <Skeleton className="h-10 w-24" />
                            <Skeleton className="h-8 w-28" />
                        </div>
                    </div>
                    <div className="rounded-2xl bg-sec p-4">
                        <Skeleton className="h-4 w-36" />
                        <div className="mt-3 grid grid-cols-2 gap-3">
                            <Skeleton className="h-20 rounded-xl" />
                            <Skeleton className="h-20 rounded-xl" />
                        </div>
                    </div>
                </div>
            ) : null}

            {dashboard?.is_admin && (
                <Link
                    to="/admin"
                    className="w-full rounded-2xl border border-white/15 bg-sec px-4 py-3 text-center text-sm text-white"
                >
                    Управление волонтёрским проектом
                </Link>
            )}

            <div className="w-full">
                <h1 className="mb-2 text-xl text-white">
                    Ближайшие мероприятия
                </h1>

                {requestError ? (
                    <p role="alert" className="text-white">{requestError}</p>
                ) : events === null ? (
                    <div className="flex flex-col">
                        {[0, 1, 2].map((item) => (
                            <div key={item} className="flex flex-col gap-3 border-y border-sec p-3">
                                <div className="flex items-center gap-3">
                                    <Skeleton className="h-10 w-20" />
                                    <Skeleton className="h-5 w-40" />
                                    <Skeleton className="ml-auto size-10 rounded-xl" />
                                </div>
                                <div className="flex items-center justify-between">
                                    <Skeleton className="h-4 w-24" />
                                    <Skeleton className="h-9 w-28 rounded-xl" />
                                </div>
                            </div>
                        ))}
                    </div>
                ) : events.length ? (
                    events.map((event) => (
                        <EventNode
                            key={event.event_id}
                            date={event.date}
                            title={event.title}
                            description={event.description}
                            registered={event.registered}
                            registeredCount={event.registered_count}
                            capacity={event.capacity}
                            isPending={pendingEventId === event.event_id}
                            onToggleRegistration={() => toggleRegistration(event)}
                        />
                    ))
                ) : (
                    <p className="text-white">Ближайших мероприятий пока нет.</p>
                )}
                {actionError && <p role="alert" className="mt-3 text-red-200">{actionError}</p>}
            </div>
        </div>
    );
}