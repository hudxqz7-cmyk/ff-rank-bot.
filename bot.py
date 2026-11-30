import os
import sqlite3
from pathlib import Path
from datetime import datetime, timedelta, timezone

import discord
from discord import app_commands
from discord.ext import commands

# ============================================================
# FF RANK SYSTEM TREM
# Compatível com banco SQLite já utilizado pelo bot.
# ============================================================

TOKEN = os.getenv("DISCORD_TOKEN") or os.getenv("TOKEN")
ADMIN_ROLE_ID = 1574625648868327530
GENERAL_CHANNEL_ID = 1574568353350291496
SEASON_CHANNEL_ID = 1574624786045210724
ANNOUNCEMENT_CHANNEL_ID = 1574868120164765807

SEASON_DAYS = 15
DATABASE_PATH = os.getenv("DATABASE_PATH", "/data/ff_rank.sqlite")
BACKUP_DIR = os.getenv("BACKUP_DIR", "/data/backups")

DEFAULT_WIN_XP = int(os.getenv("WIN_XP", "20"))
DEFAULT_LOSS_XP = int(os.getenv("LOSS_XP", "5"))
DEFAULT_MVP_XP = int(os.getenv("MVP_XP", "10"))

intents = discord.Intents.default()
intents.members = True
bot = commands.Bot(command_prefix="!", intents=intents)


def db():
    Path(DATABASE_PATH).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DATABASE_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def now():
    return datetime.now(timezone.utc).isoformat()


def init_db():
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS players(
            guild_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            xp INTEGER NOT NULL DEFAULT 0,
            wins INTEGER NOT NULL DEFAULT 0,
            losses INTEGER NOT NULL DEFAULT 0,
            mvps INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(guild_id,user_id)
        );

        CREATE TABLE IF NOT EXISTS seasons(
            guild_id INTEGER PRIMARY KEY,
            season_no INTEGER NOT NULL,
            started_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS matches(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id INTEGER,
            season_no INTEGER,
            created_at TEXT,
            registered_by INTEGER,
            winners TEXT,
            losers TEXT,
            mvp INTEGER
        );

        CREATE TABLE IF NOT EXISTS xp_adjustments(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id INTEGER,
            user_id INTEGER,
            amount INTEGER,
            reason TEXT,
            admin_id INTEGER,
            created_at TEXT
        );

        CREATE TABLE IF NOT EXISTS panels(
            guild_id INTEGER PRIMARY KEY,
            channel_id INTEGER,
            message_id INTEGER
        );

        CREATE TABLE IF NOT EXISTS guild_settings(
            guild_id INTEGER PRIMARY KEY,
            win_xp INTEGER NOT NULL,
            loss_xp INTEGER NOT NULL,
            mvp_xp INTEGER NOT NULL
        );
        """)
        # Migração segura: bancos antigos continuam funcionando.
        c.execute(
            """INSERT OR IGNORE INTO guild_settings
               (guild_id,win_xp,loss_xp,mvp_xp) VALUES(?,?,?,?)""",
            (0, DEFAULT_WIN_XP, DEFAULT_LOSS_XP, DEFAULT_MVP_XP)
        )


def get_settings(gid):
    with db() as c:
        row = c.execute(
            "SELECT * FROM guild_settings WHERE guild_id=?", (gid,)
        ).fetchone()
        if row:
            return dict(row)
        values = (gid, DEFAULT_WIN_XP, DEFAULT_LOSS_XP, DEFAULT_MVP_XP)
        c.execute(
            "INSERT OR IGNORE INTO guild_settings VALUES(?,?,?,?)", values
        )
        return {
            "guild_id": gid,
            "win_xp": DEFAULT_WIN_XP,
            "loss_xp": DEFAULT_LOSS_XP,
            "mvp_xp": DEFAULT_MVP_XP,
        }


def set_settings(gid, win_xp, loss_xp, mvp_xp):
    with db() as c:
        c.execute(
            """INSERT INTO guild_settings(guild_id,win_xp,loss_xp,mvp_xp)
               VALUES(?,?,?,?)
               ON CONFLICT(guild_id) DO UPDATE SET
               win_xp=excluded.win_xp,
               loss_xp=excluded.loss_xp,
               mvp_xp=excluded.mvp_xp""",
            (gid, win_xp, loss_xp, mvp_xp)
        )


def admin(member):
    return (
        getattr(member, "guild_permissions", None)
        and member.guild_permissions.administrator
    ) or any(r.id == ADMIN_ROLE_ID for r in getattr(member, "roles", []))


def ensure_player(conn, gid, uid):
    conn.execute(
        "INSERT OR IGNORE INTO players(guild_id,user_id) VALUES(?,?)",
        (gid, uid)
    )


def season(gid):
    with db() as c:
        row = c.execute(
            "SELECT * FROM seasons WHERE guild_id=?", (gid,)
        ).fetchone()
        if not row:
            c.execute(
                "INSERT INTO seasons VALUES(?,?,?)", (gid, 1, now())
            )
            return 1

        started = datetime.fromisoformat(row["started_at"])
        if started.tzinfo is None:
            started = started.replace(tzinfo=timezone.utc)

        if datetime.now(timezone.utc) - started >= timedelta(days=SEASON_DAYS):
            new_season = row["season_no"] + 1
            c.execute(
                "UPDATE seasons SET season_no=?,started_at=? WHERE guild_id=?",
                (new_season, now(), gid)
            )
            return new_season
        return row["season_no"]


def profile(gid, uid):
    with db() as c:
        row = c.execute(
            "SELECT * FROM players WHERE guild_id=? AND user_id=?",
            (gid, uid)
        ).fetchone()
        return dict(row) if row else {
            "guild_id": gid, "user_id": uid,
            "xp": 0, "wins": 0, "losses": 0, "mvps": 0
        }


def profile_embed(member, data):
    embed = discord.Embed(
        title=f"👤 Perfil de {member.display_name}",
        color=discord.Color.blurple()
    )
    embed.set_thumbnail(url=member.display_avatar.url)
    embed.add_field(name="⭐ XP", value=f"**{data['xp']}**", inline=True)
    embed.add_field(name="🏆 Vitórias", value=str(data["wins"]), inline=True)
    embed.add_field(name="💀 Derrotas", value=str(data["losses"]), inline=True)
    embed.add_field(name="🥇 MVPs", value=str(data["mvps"]), inline=True)
    total = data["wins"] + data["losses"]
    rate = (data["wins"] / total * 100) if total else 0
    embed.add_field(name="📈 Taxa de vitória", value=f"{rate:.1f}%", inline=True)
    return embed


def ranking_embed(gid, guild):
    sn = season(gid)
    # O ranking usa a mesma coluna XP exibida no perfil.
    with db() as c:
        rows = c.execute(
            """SELECT user_id,xp,wins,losses,mvps FROM players
               WHERE guild_id=? ORDER BY xp DESC,wins DESC,mvps DESC""",
            (gid,)
        ).fetchall()

    embed = discord.Embed(
        title=f"🏆 FF RANK SYSTEM TREM — Ranking Geral | Temporada {sn}",
        description="Pontuação sincronizada diretamente com os perfis.",
        color=discord.Color.gold()
    )
    if not rows:
        embed.description = "Nenhum jogador possui pontuação registrada."
        return embed

    lines = []
    for pos, row in enumerate(rows[:20], 1):
        member = guild.get_member(row["user_id"])
        name = member.display_name if member else f"<@{row['user_id']}>"
        medal = {1: "🥇", 2: "🥈", 3: "🥉"}.get(pos, f"`{pos}.`")
        lines.append(
            f"{medal} **{name}** — **{row['xp']} XP**"
            f" · {row['wins']}V/{row['losses']}D · MVP {row['mvps']}"
        )
    embed.description = "\n".join(lines)
    embed.set_footer(text="FF RANK SYSTEM TREM • COMPETITIVE")
    return embed


async def refresh_ranking(guild):
    """Atualiza o painel fixo, caso exista."""
    with db() as c:
        panel = c.execute(
            "SELECT channel_id,message_id FROM panels WHERE guild_id=?",
            (guild.id,)
        ).fetchone()

    if panel:
        channel = guild.get_channel(panel["channel_id"])
        if channel is None:
            try:
                channel = await bot.fetch_channel(panel["channel_id"])
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                channel = None
        if channel:
            try:
                message = await channel.fetch_message(panel["message_id"])
                await message.edit(embed=ranking_embed(guild.id, guild))
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                pass

    # Atualiza também o canal geral configurado, sem criar mensagens repetidas.
    # O ranking publicado permanentemente é controlado por /painel_fixo.


def save_match(gid, author_id, winners, losers, mvp):
    if not winners or not losers:
        raise ValueError("Selecione vencedores e perdedores.")
    if len(winners) > 5 or len(losers) > 5:
        raise ValueError("Cada equipe pode ter no máximo 5 jogadores.")
    if len(set(winners + losers)) != len(winners) + len(losers):
        raise ValueError("Um jogador não pode estar nas duas equipes.")
    if mvp not in winners + losers:
        raise ValueError("O MVP precisa participar da partida.")

    sn = season(gid)
    settings = get_settings(gid)

    with db() as c:
        cur = c.execute(
            """INSERT INTO matches
               (guild_id,season_no,created_at,registered_by,winners,losers,mvp)
               VALUES(?,?,?,?,?,?,?)""",
            (
                gid, sn, now(), author_id,
                ",".join(map(str, winners)),
                ",".join(map(str, losers)), mvp
            )
        )
        match_id = cur.lastrowid

        for uid in winners:
            ensure_player(c, gid, uid)
            c.execute(
                "UPDATE players SET xp=xp+?,wins=wins+1 WHERE guild_id=? AND user_id=?",
                (settings["win_xp"], gid, uid)
            )
        for uid in losers:
            ensure_player(c, gid, uid)
            c.execute(
                "UPDATE players SET xp=xp+?,losses=losses+1 WHERE guild_id=? AND user_id=?",
                (settings["loss_xp"], gid, uid)
            )

        ensure_player(c, gid, mvp)
        c.execute(
            "UPDATE players SET xp=xp+?,mvps=mvps+1 WHERE guild_id=? AND user_id=?",
            (settings["mvp_xp"], gid, mvp)
        )

    return match_id, settings


def backup_db():
    Path(BACKUP_DIR).mkdir(parents=True, exist_ok=True)
    destination = Path(BACKUP_DIR) / (
        f"ff_rank_{datetime.now().strftime('%Y%m%d_%H%M%S')}.sqlite"
    )
    with db() as source:
        target = sqlite3.connect(str(destination))
        source.backup(target)
        target.close()

    backups = sorted(
        Path(BACKUP_DIR).glob("ff_rank_*.sqlite"),
        key=lambda p: p.stat().st_mtime,
        reverse=True
    )
    for old in backups[30:]:
        try:
            old.unlink()
        except OSError:
            pass
    return destination


class MatchView(discord.ui.View):
    def __init__(self, gid, owner_id):
        super().__init__(timeout=300)
        self.gid = gid
        self.owner_id = owner_id
        self.winners = []
        self.losers = []
        self.mvp = None

    async def interaction_check(self, interaction):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "Somente quem abriu o registro pode usar este formulário.",
                ephemeral=True
            )
            return False
        if not admin(interaction.user):
            await interaction.response.send_message(
                "Apenas administradores podem registrar partidas.",
                ephemeral=True
            )
            return False
        return True

    @discord.ui.select(
    cls=discord.ui.UserSelect,
        placeholder="Selecione os VENCEDORES (até 5)",
        min_values=1, max_values=5, row=0
    )
    async def win_select(self, interaction, select):
        self.winners = [user.id for user in select.values]
        await interaction.response.send_message(
            f"Vencedores selecionados: {len(self.winners)}.", ephemeral=True
        )

    @discord.ui.select(
    cls=discord.ui.UserSelect,
        placeholder="Selecione os PERDEDORES (até 5)",
        min_values=1, max_values=5, row=1
    )
    async def lose_select(self, interaction, select):
        self.losers = [user.id for user in select.values]
        await interaction.response.send_message(
            f"Perdedores selecionados: {len(self.losers)}.", ephemeral=True
        )

    @discord.ui.select(
    cls=discord.ui.UserSelect,
        placeholder="Selecione o MVP",
        min_values=1, max_values=1, row=2
    )
    async def mvp_select(self, interaction, select):
        self.mvp = select.values[0].id
        await interaction.response.send_message(
            f"MVP selecionado: {select.values[0].mention}.", ephemeral=True
        )

    @discord.ui.button(
        label="Confirmar registro", style=discord.ButtonStyle.success, row=3
    )
    async def confirm(self, interaction, button):
        if not self.winners or not self.losers or self.mvp is None:
            return await interaction.response.send_message(
                "Selecione vencedores, perdedores e MVP antes de confirmar.",
                ephemeral=True
            )
        try:
            match_id, settings = save_match(
                self.gid, interaction.user.id,
                self.winners, self.losers, self.mvp
            )
        except ValueError as error:
            return await interaction.response.send_message(
                str(error), ephemeral=True
            )

        for item in self.children:
            item.disabled = True

        await interaction.response.edit_message(
            content=(
                f"✅ **Partida #{match_id} registrada!**\n"
                f"Vitória: +{settings['win_xp']} XP | "
                f"Derrota: +{settings['loss_xp']} XP | "
                f"MVP: +{settings['mvp_xp']} XP\n"
                "O XP dos perfis e do ranking foi atualizado."
            ),
            view=self
        )

        await refresh_ranking(interaction.guild)

        channel = interaction.guild.get_channel(ANNOUNCEMENT_CHANNEL_ID)
        if channel:
            winner_text = ", ".join(f"<@{uid}>" for uid in self.winners)
            loser_text = ", ".join(f"<@{uid}>" for uid in self.losers)
            await channel.send(
                f"⚔️ **Partida #{match_id}**\n"
                f"🏆 Vencedores: {winner_text}\n"
                f"💀 Derrotados: {loser_text}\n"
                f"🥇 MVP: <@{self.mvp}>"
            )


class Panel(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Registrar partida", emoji="⚔️",
        style=discord.ButtonStyle.success, custom_id="ffrank:register"
    )
    async def register(self, interaction, button):
        if not admin(interaction.user):
            return await interaction.response.send_message(
                "Apenas administradores podem registrar partidas.",
                ephemeral=True
            )
        await interaction.response.send_message(
            "Selecione os jogadores nas listas e confirme:",
            view=MatchView(interaction.guild_id, interaction.user.id),
            ephemeral=True
        )

    @discord.ui.button(
        label="Ranking", emoji="🏆",
        style=discord.ButtonStyle.primary, custom_id="ffrank:ranking"
    )
    async def rank(self, interaction, button):
        await interaction.response.send_message(
            embed=ranking_embed(interaction.guild_id, interaction.guild),
            ephemeral=True
        )

    @discord.ui.button(
        label="Meu perfil", emoji="👤",
        style=discord.ButtonStyle.secondary, custom_id="ffrank:profile"
    )
    async def prof(self, interaction, button):
        data = profile(interaction.guild_id, interaction.user.id)
        await interaction.response.send_message(
            embed=profile_embed(interaction.user, data), ephemeral=True
        )

    @discord.ui.button(
        label="Backup", emoji="💾",
        style=discord.ButtonStyle.secondary, custom_id="ffrank:backup"
    )
    async def backup(self, interaction, button):
        if not admin(interaction.user):
            return await interaction.response.send_message(
                "Apenas administradores.", ephemeral=True
            )
        path = backup_db()
        await interaction.response.send_message(
            f"✅ Backup criado: `{path.name}`", ephemeral=True
        )

    @discord.ui.button(
        label="Pontuação", emoji="📊",
        style=discord.ButtonStyle.secondary, custom_id="ffrank:points"
    )
    async def points(self, interaction, button):
        settings = get_settings(interaction.guild_id)
        await interaction.response.send_message(
            f"🏆 Vitória: **{settings['win_xp']} XP**\n"
            f"💀 Derrota: **{settings['loss_xp']} XP**\n"
            f"🥇 MVP: **{settings['mvp_xp']} XP**",
            ephemeral=True
        )


class ResetConfirmView(discord.ui.View):
    def __init__(self, guild_id, owner_id):
        super().__init__(timeout=30)
        self.guild_id = guild_id
        self.owner_id = owner_id

    async def interaction_check(self, interaction):
        if interaction.user.id != self.owner_id or not admin(interaction.user):
            await interaction.response.send_message(
                "Somente o administrador que iniciou o reset pode confirmar.",
                ephemeral=True
            )
            return False
        return True

    @discord.ui.button(
        label="SIM, APAGAR TUDO", style=discord.ButtonStyle.danger
    )
    async def confirm(self, interaction, button):
        with db() as c:
            c.execute("DELETE FROM players WHERE guild_id=?", (self.guild_id,))
            c.execute("DELETE FROM matches WHERE guild_id=?", (self.guild_id,))
            c.execute(
                "DELETE FROM xp_adjustments WHERE guild_id=?", (self.guild_id,)
            )
            c.execute("DELETE FROM seasons WHERE guild_id=?", (self.guild_id,))
        for item in self.children:
            item.disabled = True
        await interaction.response.edit_message(
            content=(
                "🧹 **Reset completo realizado.** XP, estatísticas e histórico "
                "de partidas foram apagados. A temporada será reiniciada "
                "quando houver uma nova consulta."
            ),
            view=self
        )
        await refresh_ranking(interaction.guild)

    @discord.ui.button(
        label="Cancelar", style=discord.ButtonStyle.secondary
    )
    async def cancel(self, interaction, button):
        for item in self.children:
            item.disabled = True
        await interaction.response.edit_message(
            content="Reset cancelado. Nenhum dado foi apagado.", view=self
        )


@bot.event
async def on_ready():
    init_db()
    if not getattr(bot, "_persistent_views_added", False):
        bot.add_view(Panel())
        bot._persistent_views_added = True
    try:
        synced = await bot.tree.sync()
        print(f"{len(synced)} comandos sincronizados.")
    except Exception as error:
        print("Erro ao sincronizar comandos:", error)
    print(f"FF RANK SYSTEM TREM online: {bot.user}")


@bot.tree.command(name="painel", description="Mostra o painel do FF Rank")
async def painel(interaction: discord.Interaction):
    await interaction.response.send_message(
        "🎮 **FF RANK SYSTEM TREM**", view=Panel(), ephemeral=True
    )


@bot.tree.command(
    name="painel_fixo",
    description="Publica ou atualiza o painel permanente de ranking"
)
@app_commands.describe(canal="Canal onde o painel será publicado")
async def painel_fixo(
    interaction: discord.Interaction, canal: discord.TextChannel
):
    if not admin(interaction.user):
        return await interaction.response.send_message(
            "Sem permissão.", ephemeral=True
        )

    embed = ranking_embed(interaction.guild_id, interaction.guild)
    embed.description = (
        "Use os botões para consultar ranking e perfil. "
        "O ranking é atualizado após cada partida."
    ) + "\n\n" + (embed.description or "")

    with db() as c:
        old = c.execute(
            "SELECT channel_id,message_id FROM panels WHERE guild_id=?",
            (interaction.guild_id,)
        ).fetchone()

    message = None
    if old and old["channel_id"] == canal.id:
        try:
            message = await canal.fetch_message(old["message_id"])
            await message.edit(embed=embed, view=Panel())
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            message = None

    if message is None:
        message = await canal.send(embed=embed, view=Panel())

    with db() as c:
        c.execute(
            "INSERT OR REPLACE INTO panels VALUES(?,?,?)",
            (interaction.guild_id, canal.id, message.id)
        )
    await interaction.response.send_message(
        f"✅ Painel publicado/atualizado em {canal.mention}.",
        ephemeral=True
    )


@bot.tree.command(name="ranking", description="Mostra o ranking atual")
async def ranking_cmd(interaction: discord.Interaction):
    await interaction.response.send_message(
        embed=ranking_embed(interaction.guild_id, interaction.guild)
    )


@bot.tree.command(name="perfil", description="Consulta seu perfil ou o de um jogador")
@app_commands.describe(membro="Jogador que deseja consultar (opcional)")
async def perfil(
    interaction: discord.Interaction, membro: discord.Member = None
):
    target = membro or interaction.user
    await interaction.response.send_message(
        embed=profile_embed(target, profile(interaction.guild_id, target.id))
    )


async def change_xp(interaction, member, quantity, reason, multiplier):
    if not admin(interaction.user):
        return await interaction.response.send_message(
            "Sem permissão.", ephemeral=True
        )

    amount = quantity * multiplier
    with db() as c:
        ensure_player(c, interaction.guild_id, member.id)
        c.execute(
            """UPDATE players SET xp=MAX(0,xp+?)
               WHERE guild_id=? AND user_id=?""",
            (amount, interaction.guild_id, member.id)
        )
        c.execute(
            """INSERT INTO xp_adjustments
               (guild_id,user_id,amount,reason,admin_id,created_at)
               VALUES(?,?,?,?,?,?)""",
            (
                interaction.guild_id, member.id, amount,
                reason, interaction.user.id, now()
            )
        )

    updated = profile(interaction.guild_id, member.id)
    await refresh_ranking(interaction.guild)
    await interaction.response.send_message(
        f"✅ XP de {member.mention}: **{amount:+} XP**.\n"
        f"Saldo atual: **{updated['xp']} XP**.\nMotivo: {reason}"
    )


@bot.tree.command(name="addxp", description="Adiciona XP a um jogador (admin)")
@app_commands.describe(
    membro="Jogador", quantidade="Quantidade de XP", motivo="Motivo do ajuste"
)
async def addxp(
    interaction: discord.Interaction,
    membro: discord.Member,
    quantidade: app_commands.Range[int, 1, 100000],
    motivo: str = "Ajuste administrativo"
):
    await change_xp(interaction, membro, quantidade, motivo, 1)


@bot.tree.command(name="removexp", description="Remove XP de um jogador (admin)")
@app_commands.describe(
    membro="Jogador", quantidade="Quantidade de XP", motivo="Motivo do ajuste"
)
async def removexp(
    interaction: discord.Interaction,
    membro: discord.Member,
    quantidade: app_commands.Range[int, 1, 100000],
    motivo: str = "Ajuste administrativo"
):
    await change_xp(interaction, membro, quantidade, motivo, -1)


@bot.tree.command(name="setxp", description="Define o XP exato de um jogador (admin)")
@app_commands.describe(
    membro="Jogador", quantidade="Novo total de XP", motivo="Motivo do ajuste"
)
async def setxp(
    interaction: discord.Interaction,
    membro: discord.Member,
    quantidade: app_commands.Range[int, 0, 1000000],
    motivo: str = "Ajuste administrativo"
):
    if not admin(interaction.user):
        return await interaction.response.send_message(
            "Sem permissão.", ephemeral=True
        )

    old_xp = profile(interaction.guild_id, membro.id)["xp"]
    delta = quantidade - old_xp
    with db() as c:
        ensure_player(c, interaction.guild_id, membro.id)
        c.execute(
            "UPDATE players SET xp=? WHERE guild_id=? AND user_id=?",
            (quantidade, interaction.guild_id, membro.id)
        )
        c.execute(
            """INSERT INTO xp_adjustments
               (guild_id,user_id,amount,reason,admin_id,created_at)
               VALUES(?,?,?,?,?,?)""",
            (
                interaction.guild_id, membro.id, delta,
                motivo, interaction.user.id, now()
            )
        )

    await refresh_ranking(interaction.guild)
    await interaction.response.send_message(
        f"✅ XP de {membro.mention} definido para **{quantidade} XP** "
        f"(alteração {delta:+})."
    )


@bot.tree.command(name="configxp", description="Configura XP de vitória, derrota e MVP (admin)")
@app_commands.describe(
    vitoria="XP recebido por vitória",
    derrota="XP recebido por derrota",
    mvp="Bônus de XP por MVP"
)
async def configxp(
    interaction: discord.Interaction,
    vitoria: app_commands.Range[int, 0, 100000],
    derrota: app_commands.Range[int, 0, 100000],
    mvp: app_commands.Range[int, 0, 100000]
):
    if not admin(interaction.user):
        return await interaction.response.send_message(
            "Sem permissão.", ephemeral=True
        )

    set_settings(interaction.guild_id, vitoria, derrota, mvp)
    await interaction.response.send_message(
        "✅ **Pontuação atualizada!**\n"
        f"🏆 Vitória: **{vitoria} XP**\n"
        f"💀 Derrota: **{derrota} XP**\n"
        f"🥇 MVP: **{mvp} XP**\n"
        "Os novos valores serão aplicados às próximas partidas."
    )


@bot.tree.command(name="resetar", description="Apaga XP e histórico de partidas (admin)")
async def resetar(interaction: discord.Interaction):
    if not admin(interaction.user):
        return await interaction.response.send_message(
            "Sem permissão.", ephemeral=True
        )
    await interaction.response.send_message(
        "⚠️ **ATENÇÃO: esta ação é irreversível!**\n"
        "Serão apagados o XP, as estatísticas e todo o histórico de partidas "
        "deste servidor. As configurações de XP e o painel serão mantidos.\n"
        "Deseja realmente continuar?",
        view=ResetConfirmView(interaction.guild_id, interaction.user.id),
        ephemeral=True
    )


@bot.tree.command(name="backup", description="Cria backup do banco de dados (admin)")
async def backup_cmd(interaction: discord.Interaction):
    if not admin(interaction.user):
        return await interaction.response.send_message(
            "Sem permissão.", ephemeral=True
        )
    path = backup_db()
    await interaction.response.send_message(
        f"✅ Backup criado: `{path.name}`", ephemeral=True
    )


@bot.tree.command(name="temporada", description="Mostra a temporada atual")
async def temporada_cmd(interaction: discord.Interaction):
    number = season(interaction.guild_id)
    with db() as c:
        row = c.execute(
            "SELECT started_at FROM seasons WHERE guild_id=?",
            (interaction.guild_id,)
        ).fetchone()

    start = datetime.fromisoformat(row["started_at"])
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    end = start + timedelta(days=SEASON_DAYS)
    await interaction.response.send_message(
        f"📅 **Temporada {number}**\n"
        f"Início: <t:{int(start.timestamp())}:F>\n"
        f"Fim previsto: <t:{int(end.timestamp())}:F>"
    )


@bot.tree.error
async def command_error(interaction: discord.Interaction, error):
    original = getattr(error, "original", error)
    message = f"Erro ao executar comando: {original}"
    try:
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)
    except discord.HTTPException:
        pass


if __name__ == "__main__":
    if not TOKEN:
        raise RuntimeError(
            "Configure DISCORD_TOKEN nas variáveis de ambiente do Railway."
        )
    init_db()
    bot.run(TOKEN)
