import { useEffect, useState } from "react";

import TopThreeRating from "../components/TopThreeRating";
import RatingNode from "../components/RatingNode";
import Skeleton from "../components/Skeleton";
import { apiRequest } from "../telegram";

interface UserData {
    rank: number;
    telegram_id: number;
    username: string | null;
    first_name: string;
    score: number;
    photo_url: string | null;
    faculty: string | null;
    course: string | null;
}

export default function RatingPage() {
    const [data, setData] = useState<UserData[] | null>(null);
    const [error, setError] = useState<string | null>(null);

    useEffect(() => {
        const controller = new AbortController();
        apiRequest<UserData[]>("/me/rating", { signal: controller.signal })
            .then(setData)
            .catch((requestError: unknown) => {
                if (controller.signal.aborted) return;
                console.error(requestError);
                setError(requestError instanceof Error
                    ? requestError.message
                    : "Не удалось загрузить таблицу рейтинга.");
            });
        return () => controller.abort();
    }, []);

    return (
        <div className="flex flex-col items-start gap-6">
            <h1 className="text-xl text-white">Таблица рейтинга</h1>
            {error ? (
                <p role="alert" className="text-white">{error}</p>
            ) : data === null ? (
                <>
                    <div className="flex w-full items-end justify-center gap-2 rounded-3xl bg-sec px-2 pt-8">
                        {[3, 1, 2].map((place) => (
                            <div key={place} className="flex flex-1 flex-col items-center gap-1">
                                <Skeleton className="h-5 w-full max-w-20" />
                                <Skeleton
                                    className={`w-full max-w-15 ${
                                        place === 1 ? "h-40" : place === 2 ? "h-30" : "h-25"
                                    }`}
                                />
                            </div>
                        ))}
                    </div>
                    <div className="w-full">
                        {[0, 1, 2, 3].map((item) => (
                            <div
                                key={item}
                                className="flex w-full items-center gap-3 border-y border-sec p-3"
                            >
                                <Skeleton className="h-6 w-8" />
                                <Skeleton className="size-9 shrink-0 rounded-full" />
                                <div className="min-w-0 flex-1">
                                    <Skeleton className="h-5 w-32" />
                                    <Skeleton className="mt-2 h-3 w-24" />
                                </div>
                                <Skeleton className="h-6 w-14" />
                            </div>
                        ))}
                    </div>
                </>
            ) : data.length === 0 ? (
                <p className="text-white">Пока нет участников с открытой статистикой.</p>
            ) : (
                <TopThreeRating users={data} />
            )}
            <div className="w-full">
                {data?.map((user) => (
                    <RatingNode
                        key={user.telegram_id}
                        place={user.rank}
                        nickname={user.username
                            ? `@${user.username}`
                            : user.first_name}
                        avatar={user.photo_url ?? undefined}
                        score={user.score}
                        faculty={user.faculty}
                        course={user.course}
                    />
                ))}
            </div>
        </div>
    )
}