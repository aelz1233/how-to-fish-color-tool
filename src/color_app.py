import json
import os
import queue
import sys
import threading
import time
import tkinter as tk
from pathlib import Path

import frida
import psutil


GAME = "How to Fish.exe"
CHOICES = [("ЗЕЛЁНЫЙ", 2, "#57ca5b"), ("ЧЁРНЫЙ", 0, "#55525b"), ("КРАСНЫЙ", 1, "#d93145")]
NAMES = {0: "чёрный", 1: "красный", 2: "зелёный"}


def find_game():
    preferred = os.environ.get("HTF_TEST_PID")
    found = []
    for process in psutil.process_iter(["pid", "name", "exe"]):
        if process.info["name"] == GAME and process.info["exe"]:
            found.append((process.pid, Path(process.info["exe"])))
    if preferred:
        return next(((pid, path) for pid, path in found if pid == int(preferred)), None)
    return next(((pid, path) for pid, path in found if "SteamLibrary" in str(path)), found[0] if found else None)


def script_source(game, agent):
    return r"""
const mono=Process.getModuleByName('mono-2.0-bdwgc.dll');
function fn(n,r,a){return new NativeFunction(mono.getExportByName(n),r,a);}
function str(s){return Memory.allocUtf8String(s);}
const domain=fn('mono_get_root_domain','pointer',[])();
fn('mono_thread_attach','pointer',['pointer'])(domain);
const open=fn('mono_domain_assembly_open','pointer',['pointer','pointer']);
const image=fn('mono_assembly_get_image','pointer',['pointer']);
const cls=fn('mono_class_from_name','pointer',['pointer','pointer','pointer']);
const method=fn('mono_class_get_method_from_name','pointer',['pointer','pointer','int']);
const compile=fn('mono_compile_method','pointer',['pointer']);
const invoke=fn('mono_runtime_invoke','pointer',['pointer','pointer','pointer','pointer']);
const unbox=fn('mono_object_unbox','pointer',['pointer']);
const game=open(domain,str(GAME_PATH));
const agent=open(domain,str(AGENT_PATH));
if(game.isNull()||agent.isNull())throw Error('Не удалось загрузить сборку игры или программы.');
const local=cls(image(game),str(''),str('LocalCasino'));
const manager=cls(image(game),str(''),str('CasinoManager'));
const end=method(local,str('EndRoulette'),0);
const late=method(local,str('LateUpdate'),0);
const result=method(manager,str('ServerRouletteResult'),1);
const before=method(cls(image(agent),str('HtfGreen'),str('ColorAgent')),str('BeforeEndRoulette'),1);
const after=method(cls(image(agent),str('HtfGreen'),str('ColorAgent')),str('AfterEndRoulette'),0);
const keep=method(cls(image(agent),str('HtfGreen'),str('ColorAgent')),str('KeepFinalPosition'),0);
const reset=method(cls(image(agent),str('HtfGreen'),str('ColorAgent')),str('ResetDollarBalance'),0);
const damage=method(cls(image(agent),str('HtfGreen'),str('ColorAgent')),str('SetAllWeaponDamage'),1);
const maintain=method(cls(image(agent),str('HtfGreen'),str('ColorAgent')),str('MaintainWeaponDamage'),0);
if(end.isNull()||late.isNull()||result.isNull()||before.isNull()||after.isNull()||keep.isNull()||reset.isNull()||damage.isNull()||maintain.isNull())throw Error('Метод рулетки не найден.');
let selected=-1;
let pendingReset=false;
let pendingDamage=0;
rpc.exports={
    setcolor(c){selected=(c>=0&&c<=2)?c:-1;return selected;},
    resetmoney(){pendingReset=true;return true;},
    boostdamage(factor){if(factor!==1&&factor!==2&&factor!==5&&factor!==10)return false;pendingDamage=factor;return true;}
};
function call(m,args){const exception=Memory.alloc(Process.pointerSize);exception.writePointer(NULL);invoke(m,NULL,args,exception);if(!exception.readPointer().isNull())send({event:'visual_error'});}
Interceptor.attach(compile(end),{onEnter(){
    if(selected<0)return;
    const value=Memory.alloc(4);value.writeS32(selected);
    const args=Memory.alloc(Process.pointerSize);args.writePointer(value);
    call(before,args);
},onLeave(){if(selected>=0)call(after,NULL);}});
Interceptor.attach(compile(late),{onEnter(){
    if(pendingReset){
        pendingReset=false;
        const exception=Memory.alloc(Process.pointerSize);exception.writePointer(NULL);
        const value=invoke(reset,NULL,NULL,exception);
        if(!exception.readPointer().isNull()||value.isNull())send({event:'balance_error'});
        else send({event:'balance',value:unbox(value).readS32()});
    }
    if(pendingDamage){
        const factor=pendingDamage;pendingDamage=0;
        const argument=Memory.alloc(4);argument.writeS32(factor);
        const callArgs=Memory.alloc(Process.pointerSize);callArgs.writePointer(argument);
        const exception=Memory.alloc(Process.pointerSize);exception.writePointer(NULL);
        const value=invoke(damage,NULL,callArgs,exception);
        if(!exception.readPointer().isNull()||value.isNull())send({event:'damage_error'});
        else send({event:'damage',value:unbox(value).readS32(),factor:factor});
    }
},onLeave(){call(keep,NULL);call(maintain,NULL);}});
Interceptor.attach(compile(result),{onEnter(args){
    if(selected<0)return;
    const physical=args[1].toInt32();
    args[1]=ptr(selected);
    send({event:'result',physical:physical,selected:selected});
}});
send({event:'ready'});
""".replace("GAME_PATH", json.dumps(str(game))).replace("AGENT_PATH", json.dumps(str(agent)))


class App:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("How to Fish — выбор цвета")
        self.root.geometry("380x410")
        self.root.resizable(False, False)
        self.root.configure(bg="#191b1f")
        self.events = queue.Queue()
        self.session = None
        self.script = None
        self.pid = None
        self.selected = -1
        self.connecting = False
        self.next_retry = 0.0
        tk.Label(self.root, text="ИТОГ РУЛЕТКИ", font=("Segoe UI", 11, "bold"),
                 bg="#191b1f", fg="#f0f1f2").pack(pady=(18, 5))
        self.choice = tk.Label(self.root, text="ВЫКЛЮЧЕНО", font=("Segoe UI", 20, "bold"),
                               bg="#191b1f", fg="#a7abb1")
        self.choice.pack(pady=(0, 12))
        row = tk.Frame(self.root, bg="#191b1f")
        row.pack()
        self.buttons = []
        for label, color, background in CHOICES:
            button = tk.Button(row, text=label, command=lambda c=color: self.choose(c),
                               bg=background, fg="white", activebackground=background,
                               relief="flat", width=11, height=2, font=("Segoe UI", 9, "bold"))
            button.pack(side="left", padx=3)
            self.buttons.append(button)
        self.off = tk.Button(self.root, text="Выключить выбор", command=lambda: self.choose(-1),
                             bg="#30343b", fg="#e3e5e8", relief="flat")
        self.off.pack(pady=(12, 5))
        self.reset_button = tk.Button(self.root, text="Обнулить баланс $", command=self.reset_balance,
                                      bg="#30343b", fg="#e3e5e8", relief="flat", state="disabled")
        self.reset_button.pack(pady=(2, 5))
        tk.Label(self.root, text="УРОН ВСЕГО ОРУЖИЯ", bg="#191b1f", fg="#a7abb1",
                 font=("Segoe UI", 9, "bold")).pack(pady=(7, 4))
        damage_row = tk.Frame(self.root, bg="#191b1f")
        damage_row.pack()
        self.damage_buttons = []
        for factor in (2, 5, 10):
            button = tk.Button(damage_row, text=f"×{factor}", command=lambda f=factor: self.boost_damage(f),
                               bg="#30343b", fg="#e3e5e8", relief="flat", width=9, state="disabled")
            button.pack(side="left", padx=4)
            self.damage_buttons.append(button)
        self.damage_off_button = tk.Button(self.root, text="Выключить усиление", command=lambda: self.boost_damage(1),
                                           bg="#30343b", fg="#e3e5e8", relief="flat", state="disabled")
        self.damage_off_button.pack(pady=(8, 0))
        self.status = tk.Label(self.root, text="Подключение к игре…", bg="#191b1f",
                               fg="#a7abb1", font=("Segoe UI", 9))
        self.status.pack()
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.connect()
        self.root.after(200, self.poll)

    def connect(self):
        if self.connecting or self.pid:
            return
        self.connecting = True
        threading.Thread(target=self._connect, daemon=True).start()

    def _connect(self):
        session = None
        try:
            game = find_game()
            if game is None:
                raise RuntimeError("Игра не найдена. Запустите How to Fish.")
            pid, exe = game
            assembly = exe.parent / "How to Fish_Data" / "Managed" / "Assembly-CSharp.dll"
            agent = Path(getattr(sys, "_MEIPASS", Path(__file__).parent)) / "HtfColorAgent9.dll"
            if not assembly.is_file() or not agent.is_file():
                raise RuntimeError("Файлы игры или программы не найдены.")
            session = frida.attach(pid)
            script = session.create_script(script_source(assembly, agent))
            script.on("message", lambda message, data: self.events.put(("message", message)))
            script.load()
            script.exports_sync.setcolor(self.selected)
            self.events.put(("connected", (pid, session, script)))
        except Exception as error:
            if session:
                try: session.detach()
                except Exception: pass
            self.events.put(("error", str(error)))

    def choose(self, color):
        self.selected = color
        if color < 0:
            self.choice.configure(text="ВЫКЛЮЧЕНО", fg="#a7abb1")
        else:
            label, _, foreground = next(item for item in CHOICES if item[1] == color)
            self.choice.configure(text=label, fg=foreground)
        if self.script:
            try:
                self.script.exports_sync.setcolor(color)
            except Exception as error:
                self.status.configure(text=f"Связь потеряна: {str(error)[:36]}")

    def reset_balance(self):
        if not self.script or not self.pid or not psutil.pid_exists(self.pid):
            self.status.configure(text="Нет связи с игрой")
            return
        self.reset_button.configure(state="disabled")
        try:
            self.script.exports_sync.resetmoney()
            self.status.configure(text="Обнуление баланса…")
        except Exception as error:
            self.reset_button.configure(state="normal")
            self.status.configure(text=f"Ошибка: {str(error)[:45]}")

    def boost_damage(self, factor):
        if not self.script or not self.pid or not psutil.pid_exists(self.pid):
            self.status.configure(text="Нет связи с игрой")
            return
        for button in self.damage_buttons:
            button.configure(state="disabled")
        self.damage_off_button.configure(state="disabled")
        try:
            self.script.exports_sync.boostdamage(factor)
            self.status.configure(text="Восстановление урона…" if factor == 1 else f"Установка урона ×{factor}…")
        except Exception as error:
            for button in self.damage_buttons:
                button.configure(state="normal")
            self.damage_off_button.configure(state="normal")
            self.status.configure(text=f"Ошибка: {str(error)[:45]}")

    def poll(self):
        while not self.events.empty():
            kind, value = self.events.get_nowait()
            if kind == "connected":
                self.pid, self.session, self.script = value
                self.connecting = False
                self.reset_button.configure(state="normal")
                for button in self.damage_buttons:
                    button.configure(state="normal")
                self.damage_off_button.configure(state="normal")
                self.status.configure(text=f"Подключено к игре · PID {self.pid}")
            elif kind == "error":
                self.connecting = False
                self.next_retry = time.monotonic() + 2
                self.status.configure(text=value[:55])
            elif kind == "message":
                if value.get("type") == "error":
                    self.status.configure(text=value.get("description", "Ошибка подключения")[:55])
                elif value.get("payload", {}).get("event") == "result":
                    result = value["payload"]
                    self.status.configure(text=f"Засчитан {NAMES[result['selected']]} · физически {NAMES.get(result['physical'], '?')}")
                elif value.get("payload", {}).get("event") == "visual_error":
                    self.status.configure(text="Итог изменён, положение шарика не обновлено")
                elif value.get("payload", {}).get("event") == "balance":
                    self.reset_button.configure(state="normal")
                    amount = value["payload"]["value"]
                    self.status.configure(text="Баланс $ обнулён" if amount == 0 else "Баланс доступен только в своей игре")
                elif value.get("payload", {}).get("event") == "balance_error":
                    self.reset_button.configure(state="normal")
                    self.status.configure(text="Ошибка обнуления баланса")
                elif value.get("payload", {}).get("event") == "damage":
                    for button in self.damage_buttons:
                        button.configure(state="normal")
                    self.damage_off_button.configure(state="normal")
                    result = value["payload"]
                    if result["factor"] == 1:
                        self.status.configure(text="Исходный урон восстановлен")
                    elif result["value"] >= 0:
                        self.status.configure(text=f"Режим ×{result['factor']} · оружия: {result['value']}")
                    else:
                        self.status.configure(text="Игрок ещё не загружен")
                elif value.get("payload", {}).get("event") == "damage_error":
                    for button in self.damage_buttons:
                        button.configure(state="normal")
                    self.damage_off_button.configure(state="normal")
                    self.status.configure(text="Ошибка изменения урона")
        if self.pid and not psutil.pid_exists(self.pid):
            self.pid = None
            self.script = None
            self.session = None
            self.reset_button.configure(state="disabled")
            for button in self.damage_buttons:
                button.configure(state="disabled")
            self.damage_off_button.configure(state="disabled")
            self.status.configure(text="Игра закрыта. Ожидание запуска…")
        if not self.pid and not self.connecting and time.monotonic() >= self.next_retry:
            self.next_retry = time.monotonic() + 2
            self.connect()
        self.root.after(200, self.poll)

    def close(self):
        try:
            if self.script: self.script.unload()
            if self.session: self.session.detach()
        except Exception:
            pass
        self.root.destroy()


if __name__ == "__main__":
    App().root.mainloop()
