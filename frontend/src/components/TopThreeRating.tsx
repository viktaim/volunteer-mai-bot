interface UserData {
    rank: number;
    username: string | null;
    first_name: string;
    photo_url: string | null;
}

interface Props {
    users: UserData[];
}

export default function TopThreeRating({ users }: Props) {
    const userAtRank = (rank: number) => users.find((user) => user.rank === rank);
    const third = userAtRank(3);
    const first = userAtRank(1);
    const second = userAtRank(2);
    const displayName = (user: UserData | undefined) =>
        user ? (user.username ? `@${user.username}` : user.first_name) : "—";

    return (
        <div className="w-full rounded-3xl bg-sec flex flex-row pt-8 text-white px-2 gap-2 justify-center items-end">

            <div className="flex flex-1 min-w-0 flex-col items-center gap-1">
                <h1 className="w-full truncate text-center">
                    {displayName(third)}
                </h1>
                <div className="h-25 w-full max-w-15 bg-bronze flex items-end justify-center pb-2">
                    <h1 className="text-xl">3</h1>
                </div>
            </div>

            <div className="flex flex-1 min-w-0 flex-col items-center gap-1">
                <h1 className="w-full truncate text-center">
                    {displayName(first)}
                </h1>
                <div className="h-40 w-full max-w-15 bg-gold flex items-end justify-center pb-2">
                    <h1 className="text-xl">1</h1>
                </div>
            </div>

            <div className="flex flex-1 min-w-0 flex-col items-center gap-1">
                <h1 className="w-full truncate text-center">
                    {displayName(second)}
                </h1>
                <div className="h-30 w-full max-w-15 bg-silver flex items-end justify-center pb-2">
                    <h1 className="text-xl">2</h1>
                </div>
            </div>

        </div>
    );
}